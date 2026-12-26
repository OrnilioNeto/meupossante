"""Integração com APIs de voos (chegadas em Natal - NAT)."""
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app import db
from app.models import CacheVoos, RequisicaoApiVoos

TZ_NATAL = timezone(timedelta(hours=-3))
CHAVE_CACHE_AIRLABS = 'airlabs_chegadas_nat'
CHAVE_CACHE_AIRLABS_AO_VIVO = 'airlabs_ao_vivo_nat'
CHAVE_CACHE_PLANEDATA = 'planedata_nat'
CHAVE_CACHE_CLIMA = 'clima_natal'
AIRLABS_URL = 'https://airlabs.co/api/v9/schedules'
AIRLABS_FLIGHTS_URL = 'https://airlabs.co/api/v9/flights'
PLANEDATA_URL = 'https://planedata.io/api/airports/NAT/board'
CLIMA_URL = 'https://api.open-meteo.com/v1/forecast'
NAT_LAT = -5.769822
NAT_LON = -35.36661

# Tempo estimado entre o pouso e os passageiros começarem a sair (desembarque + bagagem)
_TEMPO_SAIDA_DOMESTICO = 20
_TEMPO_SAIDA_INTERNACIONAL = 45

# Capacidade máxima aproximada (lugares) por modelo de aeronave.
# É apenas uma estimativa: a lotação real de cada voo não é divulgada.
_CAPACIDADE_AERONAVE = {
    'A319': 144,
    'A320': 174,
    'A20N': 174,
    'A321': 214,
    'A21N': 214,
    'B737': 138,
    'B738': 186,
    'B38M': 186,
    'B39M': 193,
    'B752': 200,
    'B763': 250,
    'A332': 250,
    'A333': 290,
    'E190': 106,
    'E195': 124,
    'E295': 136,
    'AT72': 70,
    'AT76': 72,
}

_CLIMA_DESCRICOES = {
    0: 'Céu limpo',
    1: 'Predomínio de sol',
    2: 'Parcialmente nublado',
    3: 'Nublado',
    45: 'Neblina',
    48: 'Neblina congelante',
    51: 'Garoa leve',
    53: 'Garoa',
    55: 'Garoa forte',
    61: 'Chuva leve',
    63: 'Chuva',
    65: 'Chuva forte',
    80: 'Pancadas de chuva',
    81: 'Pancadas de chuva',
    82: 'Pancadas fortes de chuva',
    95: 'Trovoadas',
    96: 'Trovoadas com granizo',
    99: 'Trovoadas fortes com granizo',
}

_DIAS_SEMANA = ['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom']

_STATUS_AIRLABS = {
    'scheduled': 'Previsto',
    'active': 'No ar',
    'en-route': 'No ar',
    'landed': 'Pousou',
    'cancelled': 'Cancelado',
    'divertido': 'Desviado',
    'diverted': 'Desviado',
    'incident': 'Incidente',
    'unknown': 'Desconhecido',
}

_STATUS_PLANEDATA = {
    'active': 'No ar',
    'en-route': 'No ar',
    'lost': 'Sinal perdido',
    'landed': 'Pousou',
}

# Cidades de origem mais comuns em Natal (para exibição amigável)
_CIDADES_ORIGEM = {
    'GRU': 'São Paulo',
    'CGH': 'São Paulo',
    'VCP': 'Campinas',
    'BSB': 'Brasília',
    'GIG': 'Rio de Janeiro',
    'SDU': 'Rio de Janeiro',
    'CNF': 'Belo Horizonte',
    'SSA': 'Salvador',
    'REC': 'Recife',
    'FOR': 'Fortaleza',
    'POA': 'Porto Alegre',
    'CWB': 'Curitiba',
    'BEL': 'Belém',
    'MAO': 'Manaus',
    'FLN': 'Florianópolis',
    'VIX': 'Vitória',
    'LIS': 'Lisboa',
    'MIA': 'Miami',
    'EZE': 'Buenos Aires',
    'SCL': 'Santiago',
    'MCO': 'Orlando',
    'PPB': 'Presidente Prudente',
}

# Origens internacionais mais comuns em Natal (usado só como fallback na
# escolha da companhia operadora quando a API não traz os campos cs_*)
_ORIGENS_INTERNACIONAIS = {
    'LIS', 'MIA', 'MCO', 'EZE', 'AEP', 'SCL', 'MAD', 'PTY', 'CUN', 'PUJ',
    'JFK', 'ATL', 'ORD', 'FRA', 'CDG', 'AMS', 'BOG', 'LIM', 'LHR',
}
_PREFERENCIA_DOMESTICA = ('G3', 'LA', 'JJ', 'AD')
_PREFERENCIA_INTERNACIONAL = (
    'TP', 'AF', 'KL', 'AA', 'DL', 'IB', 'CM', 'AC', 'AR', 'AM', 'UX', 'LA', 'G3', 'AD'
)


def _env_int(nome, padrao, minimo=1):
    try:
        valor = int(os.getenv(nome, str(padrao)))
    except (TypeError, ValueError):
        return padrao
    return max(minimo, valor)


def _config():
    return {
        'airlabs_key': (os.getenv('AIRLABS_API_KEY') or '').strip(),
        'cache_minutos': _env_int('VOOS_CACHE_MINUTOS', 360),
        'intervalo_minimo_minutos': _env_int('VOOS_INTERVALO_MINIMO_MINUTOS', 60),
        'limite_mensal': _env_int('VOOS_LIMITE_MENSAL', 900),
        'planedata_cache_minutos': _env_int('VOOS_PLANEDATA_CACHE_MINUTOS', 2),
        'planedata_falha_cache_minutos': _env_int('VOOS_PLANEDATA_FALHA_CACHE_MINUTOS', 10),
        'ao_vivo_cache_minutos': _env_int('VOOS_AO_VIVO_CACHE_MINUTOS', 60),
    }


def _int_ou_none(valor):
    try:
        if valor is None or valor == '':
            return None
        return int(float(valor))
    except (TypeError, ValueError):
        return None


def _ts_do_texto(texto):
    if not texto:
        return None
    for formato in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S'):
        try:
            dt = datetime.strptime(str(texto).strip(), formato).replace(tzinfo=TZ_NATAL)
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _dt_local(ts):
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), TZ_NATAL)
    except (TypeError, ValueError, OSError):
        return None


def _eh_internacional(origem):
    return (origem or '').upper() in _ORIGENS_INTERNACIONAIS


def _saida_estimada(ts, internacional):
    if ts is None:
        return '--:--'
    buffer = _TEMPO_SAIDA_INTERNACIONAL if internacional else _TEMPO_SAIDA_DOMESTICO
    dt = _dt_local(int(ts) + buffer * 60)
    return dt.strftime('%H:%M') if dt else '--:--'


def _distancia_km(lat, lon):
    """Distância em km (linha reta) até o aeroporto de Natal."""
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return None
    raio = 6371.0
    dlat = math.radians(NAT_LAT - lat)
    dlon = math.radians(NAT_LON - lon)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat)) * math.cos(math.radians(NAT_LAT)) * math.sin(dlon / 2) ** 2
    )
    return int(round(2 * raio * math.asin(math.sqrt(a))))


def _capacidade_aeronave(tipo):
    if not tipo:
        return None
    tipo = str(tipo).upper().strip()
    if tipo in _CAPACIDADE_AERONAVE:
        return _CAPACIDADE_AERONAVE[tipo]
    for codigo, lugares in _CAPACIDADE_AERONAVE.items():
        if tipo.startswith(codigo):
            return lugares
    return None


def _quando(minutos):
    if minutos is None:
        return ''
    if minutos < -2:
        return 'pousou'
    if minutos <= 1:
        return 'agora'
    if minutos < 60:
        return f'em {minutos} min'
    horas, resto = divmod(minutos, 60)
    return f'em {horas}h{resto:02d}'


def _ler_cache(chave):
    registro = CacheVoos.query.filter_by(chave=chave).first()
    if registro is None:
        return None, None
    try:
        payload = json.loads(registro.conteudo)
    except (TypeError, ValueError):
        payload = None
    return payload, registro.atualizado_em


def _gravar_cache(chave, payload, atualizado_em):
    texto = json.dumps(payload, ensure_ascii=False)
    registro = CacheVoos.query.filter_by(chave=chave).first()
    if registro is None:
        registro = CacheVoos(chave=chave, conteudo=texto, atualizado_em=atualizado_em)
        db.session.add(registro)
    else:
        registro.conteudo = texto
        registro.atualizado_em = atualizado_em
    db.session.commit()


def _periodo_mes(agora_utc):
    inicio = datetime(agora_utc.year, agora_utc.month, 1)
    if agora_utc.month == 12:
        fim = datetime(agora_utc.year + 1, 1, 1)
    else:
        fim = datetime(agora_utc.year, agora_utc.month + 1, 1)
    return inicio, fim


def _contar_requisicoes(agora_utc, fonte='airlabs'):
    inicio, fim = _periodo_mes(agora_utc)
    return RequisicaoApiVoos.query.filter(
        RequisicaoApiVoos.fonte == fonte,
        RequisicaoApiVoos.requisitado_em >= inicio,
        RequisicaoApiVoos.requisitado_em < fim,
    ).count()


def _registrar_requisicao(fonte, quando_utc):
    db.session.add(RequisicaoApiVoos(fonte=fonte, requisitado_em=quando_utc))
    db.session.commit()


def _abrir_json(url, timeout=12):
    req = Request(
        url,
        headers={
            'User-Agent': 'MeuPossante/1.0 (app pessoal de controle)',
            'Accept': 'application/json',
        },
    )
    with urlopen(req, timeout=timeout) as resposta:
        return json.loads(resposta.read().decode('utf-8'))


def _requisicao_airlabs(url_base, api_key, parametros):
    agora_utc = datetime.utcnow()
    _registrar_requisicao('airlabs', agora_utc)
    query = {'api_key': api_key}
    query.update(parametros)
    url = f'{url_base}?{urlencode(query)}'
    try:
        dados = _abrir_json(url, timeout=12)
    except HTTPError as exc:
        detalhe = ''
        try:
            corpo = exc.read().decode('utf-8', errors='ignore')
            erro = json.loads(corpo).get('error')
            if isinstance(erro, dict):
                detalhe = erro.get('message') or erro.get('code') or ''
            elif erro:
                detalhe = str(erro)
        except Exception:
            detalhe = ''
        msg = f'Erro HTTP {exc.code} na AirLabs.'
        if detalhe:
            msg = f'{msg} {detalhe}'
        raise RuntimeError(msg)
    except URLError as exc:
        raise RuntimeError(f'Falha de conexão com a AirLabs: {exc.reason}')
    except TimeoutError:
        raise RuntimeError('Tempo esgotado ao consultar a AirLabs.')
    except ValueError:
        raise RuntimeError('Resposta inválida da AirLabs.')

    if not isinstance(dados, dict):
        raise RuntimeError('Resposta inesperada da AirLabs.')
    erro = dados.get('error')
    if erro:
        if isinstance(erro, dict):
            msg = erro.get('message') or 'erro desconhecido'
            if erro.get('code'):
                msg = f'{msg} ({erro.get("code")})'
        else:
            msg = str(erro)
        raise RuntimeError(f'AirLabs retornou erro: {msg}')
    if not isinstance(dados.get('response'), list):
        raise RuntimeError('Resposta inesperada da AirLabs.')
    return dados


def _baixar_airlabs(api_key):
    return _requisicao_airlabs(AIRLABS_URL, api_key, {'arr_iata': 'NAT', 'limit': 50})


def _baixar_airlabs_ao_vivo(api_key):
    return _requisicao_airlabs(AIRLABS_FLIGHTS_URL, api_key, {'arr_iata': 'NAT'})


def _escolher_operadora(candidatos, origem):
    """Escolhe qual linha do grupo representa o voo físico (operadora).

    A AirLabs devolve uma linha por código de venda (codeshare). Os campos
    cs_airline_iata/cs_flight_iata apontam para o voo operador; quando não
    vêm preenchidos, usamos heurística pela companhia mais provável da rota.
    """
    referencias = {}
    for candidato in candidatos:
        alvo = candidato['cs_flight']
        if alvo:
            referencias[alvo] = referencias.get(alvo, 0) + 1

    if referencias:
        melhor = max(
            candidatos,
            key=lambda c: (
                referencias.get(c['voo_codigo'], 0),
                0 if c['cs_flight'] else 1,
            ),
        )
        if referencias.get(melhor['voo_codigo'], 0) > 0:
            return melhor

    sem_cs = [c for c in candidatos if not c['cs_flight']]
    pool = sem_cs or candidatos
    if origem in _ORIGENS_INTERNACIONAIS:
        preferencias = _PREFERENCIA_INTERNACIONAL
    else:
        preferencias = _PREFERENCIA_DOMESTICA
    for companhia in preferencias:
        for candidato in pool:
            if candidato['companhia'] == companhia:
                return candidato
    return pool[0]


def _normalizar_airlabs(payload):
    linhas = []
    if isinstance(payload, dict):
        linhas = payload.get('response') or []
    elif isinstance(payload, list):
        linhas = payload

    agora_ts = time.time()
    agora_local = datetime.now(TZ_NATAL)
    corte = agora_ts - 30 * 60

    # Agrupa códigos compartilhados do mesmo voo físico:
    # mesma origem + mesmos horários previstos de partida/chegada.
    grupos_fisicos = {}
    ordem_chaves = []

    for item in linhas:
        if not isinstance(item, dict):
            continue
        arr_iata = (item.get('arr_iata') or '').upper()
        if arr_iata and arr_iata != 'NAT':
            continue

        ts_previsto = _int_ou_none(item.get('arr_time_ts')) or _ts_do_texto(item.get('arr_time'))
        ts_estimado = (
            _int_ou_none(item.get('arr_actual_ts'))
            or _int_ou_none(item.get('arr_estimated_ts'))
        )
        ts_ref = ts_estimado or ts_previsto
        if ts_ref is None or ts_ref < corte:
            continue

        ts_dep = _int_ou_none(item.get('dep_time_ts')) or _ts_do_texto(item.get('dep_time'))
        origem = (item.get('dep_iata') or '').upper()
        voo_codigo = item.get('flight_iata') or item.get('flight_icao') or str(item.get('flight_number') or '')
        cs_flight = (item.get('cs_flight_iata') or '').upper()
        status_raw = (item.get('status') or 'unknown').lower()
        atraso = _int_ou_none(item.get('arr_delayed')) or 0

        candidato = {
            'item': item,
            'ts_previsto': ts_previsto,
            'ts_estimado': ts_estimado,
            'voo_codigo': voo_codigo,
            'companhia': (item.get('airline_iata') or item.get('airline_icao') or '').upper(),
            'cs_flight': cs_flight,
            'status_raw': status_raw,
            'atraso': atraso,
        }

        chave = (origem, ts_dep, ts_previsto or ts_ref)
        if chave not in grupos_fisicos:
            grupos_fisicos[chave] = []
            ordem_chaves.append(chave)
        grupos_fisicos[chave].append(candidato)

    voos = []
    for chave in ordem_chaves:
        candidatos = grupos_fisicos[chave]
        origem = chave[0]
        operadora = _escolher_operadora(candidatos, origem)

        ts_previsto = operadora['ts_previsto']
        ts_estimado = operadora['ts_estimado']
        atraso = operadora['atraso']
        status_raw = operadora['status_raw']

        if ts_estimado is None:
            for outro in candidatos:
                if outro['ts_estimado'] is not None:
                    ts_estimado = outro['ts_estimado']
                    if not atraso:
                        atraso = outro['atraso']
                    break
        if status_raw in ('', 'unknown'):
            for outro in candidatos:
                if outro['status_raw'] not in ('', 'unknown'):
                    status_raw = outro['status_raw']
                    break

        ts_ref = ts_estimado or ts_previsto
        dt_previsto = _dt_local(ts_previsto)
        dt_estimado = _dt_local(ts_estimado)
        hora_prevista = dt_previsto.strftime('%H:%M') if dt_previsto else '--:--'
        hora_estimada = None
        if dt_estimado and ts_estimado != ts_previsto:
            hora_estimada = dt_estimado.strftime('%H:%M')

        codeshares = []
        vistos_cod = set()
        for candidato in candidatos:
            codigo = candidato['voo_codigo']
            if not codigo or codigo == operadora['voo_codigo'] or codigo in vistos_cod:
                continue
            vistos_cod.add(codigo)
            codeshares.append(codigo)

        minutos = int((ts_ref - agora_ts) // 60)
        item = operadora['item']
        internacional = _eh_internacional(origem)
        voos.append({
            'ts': ts_ref,
            'ts_previsto': ts_previsto,
            'data': dt_previsto.strftime('%Y-%m-%d') if dt_previsto else '',
            'hora_prevista': hora_prevista,
            'hora_estimada': hora_estimada,
            'voo': operadora['voo_codigo'],
            'companhia': operadora['companhia'],
            'codeshares': codeshares,
            'origem': origem,
            'origem_cidade': _CIDADES_ORIGEM.get(origem, ''),
            'internacional': internacional,
            'saida_estimada': _saida_estimada(ts_ref, internacional),
            'buffer_desembarque': _TEMPO_SAIDA_INTERNACIONAL if internacional else _TEMPO_SAIDA_DOMESTICO,
            'terminal': item.get('arr_terminal') or '',
            'status': _STATUS_AIRLABS.get(status_raw, status_raw.title()),
            'status_raw': status_raw,
            'atraso': atraso,
            'minutos': minutos,
            'quando': _quando(minutos),
            'em_breve': 0 <= minutos <= 90,
            'passou': minutos < -5,
        })

    voos.sort(key=lambda v: (v['ts'], v['hora_prevista'], v['voo']))

    grupos = []
    indice = {}
    hoje = agora_local.date()
    amanha = hoje + timedelta(days=1)
    for voo in voos:
        dt = _dt_local(voo['ts'])
        data = dt.date() if dt else hoje
        if data == hoje:
            rotulo = f'Hoje · {data.strftime("%d/%m")}'
        elif data == amanha:
            rotulo = f'Amanhã · {data.strftime("%d/%m")}'
        else:
            rotulo = f'{_DIAS_SEMANA[data.weekday()]}, {data.strftime("%d/%m")}'
        chave_grupo = data.isoformat()
        if chave_grupo not in indice:
            indice[chave_grupo] = {
                'rotulo': rotulo,
                'voos': [],
            }
            grupos.append(indice[chave_grupo])
        indice[chave_grupo]['voos'].append(voo)

    return voos, grupos


def _obter_airlabs(forcar, agora_utc, cfg):
    payload, atualizado_em = _ler_cache(CHAVE_CACHE_AIRLABS)
    idade_min = None
    if atualizado_em:
        idade_min = max(0, int((agora_utc - atualizado_em).total_seconds() // 60))

    resultado = {
        'configurado': bool(cfg['airlabs_key']),
        'ok': payload is not None,
        'erro': None,
        'aviso': None,
        'atualizado_em': atualizado_em,
        'idade_min': idade_min,
        'do_cache': True,
        'total': 0,
        'grupos': [],
        'voos': [],
    }

    if not cfg['airlabs_key']:
        resultado['erro'] = (
            'AIRLABS_API_KEY não configurada no .env. '
            'Cadastre a chave gratuita da AirLabs para exibir a grade de chegadas.'
        )
        voos, grupos = _normalizar_airlabs(payload) if payload else ([], [])
        resultado.update({'ok': payload is not None, 'voos': voos, 'grupos': grupos, 'total': len(voos)})
        if resultado['atualizado_em']:
            dt_local = resultado['atualizado_em'].replace(tzinfo=timezone.utc).astimezone(TZ_NATAL)
            resultado['atualizado_em_txt'] = dt_local.strftime('%d/%m/%Y %H:%M')
        else:
            resultado['atualizado_em_txt'] = None
        return resultado

    expirado = atualizado_em is None or idade_min >= cfg['cache_minutos']
    pode_forcar = atualizado_em is None or idade_min >= cfg['intervalo_minimo_minutos']
    usadas = _contar_requisicoes(agora_utc)
    cota = cfg['limite_mensal']

    if expirado or (forcar and pode_forcar):
        if usadas >= cota:
            resultado['aviso'] = (
                f'Limite mensal de consultas à AirLabs atingido ({usadas}/{cota}). '
                'Exibindo os últimos dados em cache até o próximo mês.'
            )
            if payload is None:
                resultado['erro'] = 'Limite mensal atingido e ainda não há dados em cache.'
        else:
            try:
                novo_payload = _baixar_airlabs(cfg['airlabs_key'])
                _gravar_cache(CHAVE_CACHE_AIRLABS, novo_payload, agora_utc)
                payload = novo_payload
                atualizado_em = agora_utc
                idade_min = 0
                resultado['do_cache'] = False
                resultado['atualizado_em'] = atualizado_em
                resultado['idade_min'] = 0
            except Exception as exc:
                resultado['erro'] = str(exc) or 'Falha ao consultar a AirLabs.'
                if payload is not None:
                    resultado['aviso'] = 'Falha ao atualizar; exibindo os últimos dados em cache.'
    elif forcar:
        resultado['aviso'] = (
            f'Intervalo mínimo entre atualizações é de {cfg["intervalo_minimo_minutos"]} min. '
            'Exibindo dados em cache.'
        )

    voos, grupos = _normalizar_airlabs(payload) if payload else ([], [])
    resultado['voos'] = voos
    resultado['grupos'] = grupos
    resultado['total'] = len(voos)
    resultado['ok'] = payload is not None
    if resultado['atualizado_em']:
        dt_local = resultado['atualizado_em'].replace(tzinfo=timezone.utc).astimezone(TZ_NATAL)
        resultado['atualizado_em_txt'] = dt_local.strftime('%d/%m/%Y %H:%M')
    else:
        resultado['atualizado_em_txt'] = None
    return resultado


def _normalizar_planedata(dados):
    resultado = {
        'ok': True,
        'erro': None,
        'voos': [],
        'capacidade_total': 0,
        'fonte': 'planedata.io',
    }
    agora_ts = time.time()
    voos = []
    for item in dados.get('arrivals') or []:
        if not isinstance(item, dict):
            continue
        eta = _int_ou_none(item.get('eta'))
        origem = item.get('origin') or {}
        dt_eta = _dt_local(eta)
        status_raw = (item.get('status') or '').lower()
        minutos = int((eta - agora_ts) // 60) if eta else None
        restante = item.get('remaining_km')
        try:
            restante = int(round(float(restante))) if restante is not None else None
        except (TypeError, ValueError):
            restante = None
        aeronave = ' '.join(
            parte for parte in [item.get('aircraft'), item.get('reg')] if parte
        )
        origem_codigo = (origem.get('iata') or origem.get('code') or '').upper()
        internacional = _eh_internacional(origem_codigo)
        capacidade = _capacidade_aeronave(item.get('aircraft'))
        voos.append({
            'ts': eta or 0,
            'voo': item.get('flight') or item.get('callsign') or '—',
            'companhia': item.get('airline') or '',
            'origem': origem_codigo,
            'origem_cidade': origem.get('city') or origem.get('name') or '',
            'internacional': internacional,
            'saida_estimada': _saida_estimada(eta, internacional) if eta else '—',
            'buffer_desembarque': _TEMPO_SAIDA_INTERNACIONAL if internacional else _TEMPO_SAIDA_DOMESTICO,
            'aeronave': aeronave,
            'capacidade_estimada': capacidade,
            'hora_estimada': dt_eta.strftime('%H:%M') if dt_eta else '—',
            'data_estimada': dt_eta.strftime('%d/%m') if dt_eta else '',
            'minutos': minutos,
            'quando': _quando(minutos),
            'restante_km': restante,
            'status': _STATUS_PLANEDATA.get(status_raw, status_raw.title() or 'No ar'),
        })

    voos.sort(key=lambda v: (v['ts'], v['voo']))
    resultado['voos'] = voos
    resultado['capacidade_total'] = sum(v['capacidade_estimada'] or 0 for v in voos)
    return resultado


def _erro_planedata(exc):
    if isinstance(exc, HTTPError):
        return f'planedata.io respondeu HTTP {exc.code}.'
    if isinstance(exc, URLError):
        motivo = str(getattr(exc, 'reason', '') or '')
        if 'timed out' in motivo.lower():
            return 'Tempo esgotado ao consultar os voos ao vivo (planedata.io).'
        return 'Não foi possível consultar os voos ao vivo (planedata.io).' + (f' {motivo}' if motivo else '')
    if isinstance(exc, (TimeoutError, OSError)):
        return 'Tempo esgotado ao consultar os voos ao vivo (planedata.io).'
    if isinstance(exc, ValueError):
        return 'Resposta inválida do planedata.io.'
    return 'Não foi possível consultar os voos ao vivo (planedata.io).'


def _obter_planedata(cfg):
    resultado_erro = {
        'ok': False,
        'erro': None,
        'voos': [],
        'capacidade_total': 0,
        'fonte': 'planedata.io',
    }
    agora_utc = datetime.utcnow()
    cache_payload, cache_em = _ler_cache(CHAVE_CACHE_PLANEDATA)
    if cache_payload is not None and cache_em is not None:
        idade = (agora_utc - cache_em).total_seconds() / 60
        if isinstance(cache_payload, dict) and cache_payload.get('__erro__'):
            if idade < cfg['planedata_falha_cache_minutos']:
                resultado_erro['erro'] = str(cache_payload.get('__erro__'))
                resultado_erro['do_cache'] = True
                return resultado_erro
        elif isinstance(cache_payload, dict) and idade < cfg['planedata_cache_minutos']:
            resultado = _normalizar_planedata(cache_payload)
            resultado['do_cache'] = True
            return resultado

    try:
        dados = _abrir_json(PLANEDATA_URL, timeout=10)
        if not isinstance(dados, dict):
            raise ValueError('resposta inesperada')
        _gravar_cache(CHAVE_CACHE_PLANEDATA, dados, agora_utc)
        resultado = _normalizar_planedata(dados)
        resultado['do_cache'] = False
        return resultado
    except Exception as exc:
        msg = _erro_planedata(exc)
        _gravar_cache(CHAVE_CACHE_PLANEDATA, {'__erro__': msg}, agora_utc)
        resultado_erro['erro'] = msg
        resultado_erro['do_cache'] = False
        return resultado_erro


def _normalizar_airlabs_ao_vivo(payload, agenda_voos):
    """Fallback de voos ao vivo via AirLabs /flights quando o planedata falha."""
    linhas = payload.get('response') if isinstance(payload, dict) else payload
    if not isinstance(linhas, list):
        linhas = []

    mapa_agenda = {}
    for voo in agenda_voos or []:
        for codigo in [voo.get('voo') or ''] + list(voo.get('codeshares') or []):
            if codigo:
                mapa_agenda.setdefault(codigo.upper(), voo)

    agora_ts = time.time()
    vistos = set()
    voos = []
    for item in linhas:
        if not isinstance(item, dict):
            continue
        arr_iata = (item.get('arr_iata') or '').upper()
        if arr_iata and arr_iata != 'NAT':
            continue

        codigo = (item.get('flight_iata') or item.get('flight_icao') or '').upper()
        if not codigo or codigo in vistos:
            continue
        status_raw = (item.get('status') or '').lower()
        if status_raw in ('scheduled', 'cancelled') and item.get('lat') is None:
            continue
        vistos.add(codigo)

        agenda = mapa_agenda.get(codigo)
        if agenda is None and item.get('flight_icao'):
            agenda = mapa_agenda.get(str(item.get('flight_icao')).upper())
        eta = agenda['ts'] if agenda else None
        minutos = int((eta - agora_ts) // 60) if eta else None

        origem = (item.get('dep_iata') or (agenda.get('origem') if agenda else '') or '').upper()
        internacional = _eh_internacional(origem)
        tipo = item.get('aircraft_icao') or item.get('aircraft_iata') or ''
        capacidade = _capacidade_aeronave(tipo) or (agenda.get('capacidade_estimada') if agenda else None)
        reg = item.get('reg_number') or ''
        aeronave = ' '.join(parte for parte in [tipo, reg] if parte)
        distancia = _distancia_km(item.get('lat'), item.get('lng'))
        dt_eta = _dt_local(eta)

        saida = agenda.get('saida_estimada') if agenda else None
        if not saida or saida == '--:--':
            saida = _saida_estimada(eta, internacional) if eta else '—'

        voos.append({
            'ts': eta or 0,
            'voo': codigo,
            'companhia': item.get('airline_iata') or (agenda.get('companhia') if agenda else '') or '',
            'origem': origem,
            'origem_cidade': _CIDADES_ORIGEM.get(origem, '') or (agenda.get('origem_cidade') if agenda else ''),
            'internacional': internacional,
            'saida_estimada': saida,
            'buffer_desembarque': _TEMPO_SAIDA_INTERNACIONAL if internacional else _TEMPO_SAIDA_DOMESTICO,
            'aeronave': aeronave,
            'capacidade_estimada': capacidade,
            'hora_estimada': dt_eta.strftime('%H:%M') if dt_eta else '—',
            'data_estimada': dt_eta.strftime('%d/%m') if dt_eta else '',
            'minutos': minutos,
            'quando': _quando(minutos) if minutos is not None else '',
            'restante_km': distancia,
            'status': _STATUS_AIRLABS.get(status_raw) or 'No ar',
            'status_raw': status_raw,
        })

    voos.sort(key=lambda v: (
        v['ts'] == 0,
        v['ts'] or 0,
        v['restante_km'] if v['restante_km'] is not None else 99999,
        v['voo'],
    ))
    return voos, sum(v['capacidade_estimada'] or 0 for v in voos)


def _obter_airlabs_ao_vivo(cfg, agenda_voos, agora_utc):
    payload, atualizado_em = _ler_cache(CHAVE_CACHE_AIRLABS_AO_VIVO)
    idade_min = None
    if atualizado_em:
        idade_min = max(0, int((agora_utc - atualizado_em).total_seconds() // 60))

    resultado = {
        'ok': False,
        'erro': None,
        'aviso': None,
        'voos': [],
        'capacidade_total': 0,
        'fonte': 'AirLabs (fallback)',
        'do_cache': True,
        'idade_min': idade_min,
    }

    if payload is not None and idade_min is not None and idade_min < cfg['ao_vivo_cache_minutos']:
        voos, capacidade = _normalizar_airlabs_ao_vivo(payload, agenda_voos)
        resultado.update({'ok': True, 'voos': voos, 'capacidade_total': capacidade})
        return resultado

    chave_api = cfg.get('airlabs_key')
    if not chave_api:
        if payload is not None:
            voos, capacidade = _normalizar_airlabs_ao_vivo(payload, agenda_voos)
            resultado.update({
                'ok': True, 'voos': voos, 'capacidade_total': capacidade,
                'aviso': 'AIRLABS_API_KEY não configurada para atualizar o fallback ao vivo; exibindo último cache.',
            })
        else:
            resultado['erro'] = 'AIRLABS_API_KEY não configurada para o fallback ao vivo.'
        return resultado

    usadas = _contar_requisicoes(agora_utc)
    if usadas >= cfg['limite_mensal']:
        msg = (
            f'Limite mensal de consultas à AirLabs atingido ({usadas}/{cfg["limite_mensal"]}); '
            'não foi possível atualizar o fallback ao vivo.'
        )
        if payload is not None:
            voos, capacidade = _normalizar_airlabs_ao_vivo(payload, agenda_voos)
            resultado.update({'ok': True, 'voos': voos, 'capacidade_total': capacidade, 'aviso': msg})
        else:
            resultado['erro'] = msg
        return resultado

    try:
        novo = _baixar_airlabs_ao_vivo(chave_api)
        _gravar_cache(CHAVE_CACHE_AIRLABS_AO_VIVO, novo, agora_utc)
        voos, capacidade = _normalizar_airlabs_ao_vivo(novo, agenda_voos)
        resultado.update({
            'ok': True, 'voos': voos, 'capacidade_total': capacidade,
            'do_cache': False, 'idade_min': 0,
        })
    except Exception as exc:
        if payload is not None:
            voos, capacidade = _normalizar_airlabs_ao_vivo(payload, agenda_voos)
            resultado.update({
                'ok': True, 'voos': voos, 'capacidade_total': capacidade,
                'aviso': f'Falha ao atualizar o fallback ao vivo: {exc}',
            })
        else:
            resultado['erro'] = str(exc) or 'Falha ao consultar voos ao vivo na AirLabs.'
    return resultado


def _obter_clima():
    """Clima atual e probabilidade de chuva nas próximas horas em Natal.

    Usa a API pública Open-Meteo (sem chave) com cache próprio para não
    consultar a cada carregamento de página.
    """
    resultado = {'ok': False, 'erro': None, 'atual': None, 'proximas': []}
    cache_payload, cache_em = _ler_cache(CHAVE_CACHE_CLIMA)
    agora_utc = datetime.utcnow()
    cache_minutos = _env_int('VOOS_CLIMA_CACHE_MINUTOS', 30)

    payload = None
    if cache_payload is not None and cache_em is not None:
        idade = (agora_utc - cache_em).total_seconds() / 60
        if idade < cache_minutos:
            payload = cache_payload

    if payload is None:
        try:
            query = urlencode({
                'latitude': -5.7698,
                'longitude': -35.3666,
                'current': 'temperature_2m,precipitation,weather_code,wind_speed_10m',
                'hourly': 'precipitation_probability',
                'forecast_days': 1,
                'timezone': 'America/Fortaleza',
            })
            payload = _abrir_json(f'{CLIMA_URL}?{query}', timeout=8)
            _gravar_cache(CHAVE_CACHE_CLIMA, payload, agora_utc)
        except Exception:
            if cache_payload is not None:
                payload = cache_payload
            else:
                resultado['erro'] = 'Não foi possível consultar o clima agora.'
                return resultado

    try:
        atual = payload.get('current') or {}
        hourly = payload.get('hourly') or {}
        temp = atual.get('temperature_2m')
        codigo_tempo = _int_ou_none(atual.get('weather_code')) or 0
        descricao = _CLIMA_DESCRICOES.get(codigo_tempo, 'Tempo instável')

        agora_local = datetime.now(TZ_NATAL)
        probs_por_hora = {}
        for texto, prob in zip(hourly.get('time') or [], hourly.get('precipitation_probability') or []):
            try:
                dt = datetime.strptime(str(texto), '%Y-%m-%dT%H:%M').replace(tzinfo=TZ_NATAL)
            except ValueError:
                continue
            probs_por_hora[(dt.date(), dt.hour)] = _int_ou_none(prob)

        chuva_agora = probs_por_hora.get((agora_local.date(), agora_local.hour))
        proximas = []
        for delta in range(1, 5):
            dt = agora_local + timedelta(hours=delta)
            prob = probs_por_hora.get((dt.date(), dt.hour))
            if prob is not None:
                proximas.append({'hora': f'{dt.hour:02d}h', 'prob': prob})

        resultado.update({
            'ok': True,
            'atual': {
                'temperatura': int(round(float(temp))) if temp is not None else None,
                'descricao': descricao,
                'chuva_agora': chuva_agora,
                'vento': int(round(float(atual.get('wind_speed_10m') or 0))),
            },
            'proximas': proximas,
        })
    except Exception:
        resultado['erro'] = 'Não foi possível interpretar os dados do clima.'
    return resultado


def obter_painel_voos(forcar=False):
    agora_utc = datetime.utcnow()
    cfg = _config()

    airlabs = _obter_airlabs(bool(forcar), agora_utc, cfg)
    planedata = _obter_planedata(cfg)
    if not planedata.get('ok'):
        erro_planedata = planedata.get('erro') or 'planedata.io indisponível'
        fallback = _obter_airlabs_ao_vivo(cfg, airlabs.get('voos', []), agora_utc)
        if fallback.get('ok'):
            aviso = (
                'planedata.io indisponível no servidor '
                f'({erro_planedata}). Exibindo voos ao vivo pelo fallback da AirLabs '
                '(consome cota).'
            )
            if fallback.get('aviso'):
                aviso = f'{aviso} {fallback["aviso"]}'
            fallback['aviso'] = aviso
            fallback['erro'] = None
        else:
            erro_fallback = fallback.get('erro') or 'sem resposta'
            fallback['erro'] = f'{erro_planedata} Fallback ao vivo da AirLabs: {erro_fallback}'
        planedata = fallback
    clima = _obter_clima()

    # Cruza os voos rastreados ao vivo (planedata) com a grade (AirLabs)
    # para mostrar aeronave/capacidade também na tabela de chegadas previstas.
    live_por_codigo = {}
    for voo_live in planedata.get('voos', []):
        codigo = (voo_live.get('voo') or '').upper()
        if codigo:
            live_por_codigo[codigo] = voo_live

    for voo in airlabs.get('voos', []):
        codigos = [voo.get('voo') or ''] + list(voo.get('codeshares') or [])
        live = None
        for codigo in codigos:
            candidato = live_por_codigo.get(codigo.upper())
            if candidato is not None:
                live = candidato
                break
        if live is not None:
            voo['aeronave'] = live.get('aeronave') or ''
            voo['capacidade_estimada'] = live.get('capacidade_estimada')
            voo['voo_ao_vivo'] = True
        else:
            voo['aeronave'] = ''
            voo['capacidade_estimada'] = None
            voo['voo_ao_vivo'] = False

    usadas = _contar_requisicoes(agora_utc, 'airlabs')
    uso = {
        'usadas': usadas,
        'limite': cfg['limite_mensal'],
        'restantes': max(0, cfg['limite_mensal'] - usadas),
    }

    proxima = None
    for voo in airlabs.get('voos', []):
        if voo['minutos'] >= -5 and voo['status_raw'] != 'cancelled':
            proxima = voo
            break

    no_ar_grade = sum(
        1
        for voo in airlabs.get('voos', [])
        if voo.get('status_raw') in ('active', 'en-route')
    )

    contagem_horas = {}
    for voo in airlabs.get('voos', []):
        dt = _dt_local(voo['ts'])
        if dt is None:
            continue
        contagem_horas[dt.hour] = contagem_horas.get(dt.hour, 0) + 1

    max_qtd = max(contagem_horas.values(), default=0)
    hora_atual = datetime.now(TZ_NATAL).hour
    por_hora = [
        {
            'hora': f'{hora:02d}h',
            'qtd': qtd,
            'pico': qtd == max_qtd,
            'atual': hora == hora_atual,
        }
        for hora, qtd in sorted(contagem_horas.items())
    ]

    pico_txt = None
    if max_qtd:
        horas_pico = [
            f'{hora:02d}h' for hora in sorted(contagem_horas)
            if contagem_horas[hora] == max_qtd
        ]
        rotulo = 'voo' if max_qtd == 1 else 'voos'
        pico_txt = f'{" e ".join(horas_pico)} ({max_qtd} {rotulo})'

    proximas_2h = sum(
        1 for voo in airlabs.get('voos', [])
        if -5 <= voo['minutos'] <= 120
    )

    return {
        'airlabs': airlabs,
        'planedata': planedata,
        'clima': clima,
        'uso': uso,
        'config': cfg,
        'proxima': proxima,
        'no_ar_grade': no_ar_grade,
        'por_hora': por_hora,
        'pico_txt': pico_txt,
        'proximas_2h': proximas_2h,
        'tempo_saida_domestico': _TEMPO_SAIDA_DOMESTICO,
        'tempo_saida_internacional': _TEMPO_SAIDA_INTERNACIONAL,
        'agora_local': datetime.now(TZ_NATAL),
    }
