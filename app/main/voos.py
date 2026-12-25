"""Integração com APIs de voos (chegadas em Natal - NAT)."""
import json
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
AIRLABS_URL = 'https://airlabs.co/api/v9/schedules'
PLANEDATA_URL = 'https://planedata.io/api/airports/NAT/board'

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
_ORIGENS_INTERNACIONAIS = {'LIS', 'MIA', 'EZE', 'SCL', 'MCO'}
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


def _baixar_airlabs(api_key):
    agora_utc = datetime.utcnow()
    _registrar_requisicao('airlabs', agora_utc)
    url = f'{AIRLABS_URL}?{urlencode({"arr_iata": "NAT", "limit": 50, "api_key": api_key})}'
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


def _obter_planedata():
    resultado = {'ok': False, 'erro': None, 'voos': []}
    try:
        dados = _abrir_json(PLANEDATA_URL, timeout=10)
    except HTTPError as exc:
        resultado['erro'] = f'planedata.io respondeu HTTP {exc.code}.'
        return resultado
    except URLError:
        resultado['erro'] = 'Não foi possível consultar os voos ao vivo (planedata.io).'
        return resultado
    except (TimeoutError, OSError):
        resultado['erro'] = 'Tempo esgotado ao consultar os voos ao vivo (planedata.io).'
        return resultado
    except ValueError:
        resultado['erro'] = 'Resposta inválida do planedata.io.'
        return resultado

    if not isinstance(dados, dict):
        resultado['erro'] = 'Resposta inesperada do planedata.io.'
        return resultado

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
        voos.append({
            'ts': eta or 0,
            'voo': item.get('flight') or item.get('callsign') or '—',
            'companhia': item.get('airline') or '',
            'origem': origem.get('iata') or origem.get('code') or '',
            'origem_cidade': origem.get('city') or origem.get('name') or '',
            'aeronave': aeronave,
            'hora_estimada': dt_eta.strftime('%H:%M') if dt_eta else '—',
            'data_estimada': dt_eta.strftime('%d/%m') if dt_eta else '',
            'minutos': minutos,
            'quando': _quando(minutos),
            'restante_km': restante,
            'status': _STATUS_PLANEDATA.get(status_raw, status_raw.title() or 'No ar'),
        })

    voos.sort(key=lambda v: (v['ts'], v['voo']))
    resultado['ok'] = True
    resultado['voos'] = voos
    return resultado


def obter_painel_voos(forcar=False):
    agora_utc = datetime.utcnow()
    cfg = _config()

    airlabs = _obter_airlabs(bool(forcar), agora_utc, cfg)
    planedata = _obter_planedata()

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

    return {
        'airlabs': airlabs,
        'planedata': planedata,
        'uso': uso,
        'config': cfg,
        'proxima': proxima,
        'no_ar_grade': no_ar_grade,
        'agora_local': datetime.now(TZ_NATAL),
    }
