from flask import render_template, flash, redirect, url_for, request, session, jsonify, abort, current_app
from flask_login import login_user, logout_user, current_user, login_required
from . import bp
from app import db, oauth
from app.models import (
    User, Parametros, Custo, RegistroCusto,
    CategoriaCusto, CustoVariavel, LancamentoDiario,
    Faturamento, Abastecimento, TipoCombustivel,
    Receita, RegistroReceita, Invitation, HistoricoCustoKm
)

from .forms import LoginForm, BootstrapAdminForm, RegistrationForm, CustoForm, RegistroCustoForm, ReceitaForm, InviteForm
from urllib.parse import urlsplit
from datetime import datetime, timedelta, date
from sqlalchemy import extract, func
from calendar import monthrange
from functools import wraps
import secrets
import locale
import calendar
import unicodedata

# Configura o locale para Português do Brasil
try:
    locale.setlocale(locale.LC_TIME, 'pt_BR.UTF-8')
except locale.Error:
    locale.setlocale(locale.LC_TIME, 'C.UTF-8')


def _is_admin_user(user):
    return bool(user and user.is_authenticated and getattr(user, 'is_admin', False))


def _get_active_invite(token):
    if not token:
        return None

    invite = Invitation.query.filter_by(token=token, is_active=True).first()
    if invite is None:
        return None

    if invite.expires_at < datetime.utcnow():
        return None

    return invite


def admin_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not _is_admin_user(current_user):
            abort(403)
        return view_func(*args, **kwargs)

    return wrapped_view


@bp.before_app_request
def block_inactive_accounts():
    if current_user.is_authenticated and not bool(getattr(current_user, 'is_active', True)):
        logout_user()
        flash('Sua conta foi desativada. Fale com um administrador.', 'danger')
        return redirect(url_for('main.login'))

# --- ROTAS DE AUTENTICAÇÃO ---

@bp.route("/login", methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))
    
    user_count = User.query.count()
    if user_count == 0:
        form = BootstrapAdminForm()
        if form.validate_on_submit():
            admin_email = form.email.data.strip().lower()
            user = User(
                email=admin_email,
                name=admin_email.split('@')[0],
                role='admin',
                is_active=True,
            )
            user.set_password(form.password.data)
            db.session.add(user)
            db.session.commit()
            login_user(user, remember=True)
            flash('Administrador inicial criado com sucesso.', 'success')
            return redirect(url_for('main.index'))

        return render_template("login.html", form=form, bootstrap_mode=True)

    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user is None or not user.password_hash or not user.check_password(form.password.data):
            flash('E-mail ou senha inválidos.', 'danger')
            return redirect(url_for('main.login'))

        if not bool(getattr(user, 'is_active', True)):
            flash('Sua conta ainda não está liberada para acesso.', 'danger')
            return redirect(url_for('main.login'))
        
        login_user(user, remember=form.remember_me.data)
        next_page = request.args.get('next')
        return redirect(next_page or url_for('main.index'))
        
    return render_template("login.html", form=form, bootstrap_mode=False)

@bp.route("/register", defaults={'token': None}, methods=['GET', 'POST'])
@bp.route("/register/<token>", methods=['GET', 'POST'])
def register(token):
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))
    
    form = RegistrationForm()
    invite = _get_active_invite(token)
    token_is_valid = invite is not None

    if form.validate_on_submit():
        if not token_is_valid:
            flash('Cadastro disponível apenas com um convite válido.', 'danger')
            return redirect(url_for('main.login'))

        email_normalizado = form.email.data.strip().lower()
        if invite.email and invite.email.strip().lower() != email_normalizado:
            flash('Este convite foi emitido para outro e-mail.', 'danger')
            return render_template('register.html', form=form, token=token, invite=invite)

        user_exists = User.query.filter(func.lower(User.email) == email_normalizado).first()
        if user_exists is not None:
            flash('Este e-mail já está sendo utilizado.', 'danger')
            return render_template('register.html', form=form, token=token, invite=invite)

        user = User(email=email_normalizado)
        user.set_password(form.password.data)
        user.name = email_normalizado.split('@')[0]
        user.role = invite.role or 'user'
        user.is_active = True
        db.session.add(user)

        invite.is_active = False
        invite.used_at = datetime.utcnow()

        db.session.commit()
        login_user(user)
        flash('Conta criada com sucesso!', 'success')
        return redirect(url_for('main.index'))

    return render_template('register.html', form=form, token=token, invite=invite)

@bp.route("/login/google")
def login_google():
    redirect_uri = url_for('main.authorize', _external=True)
    return oauth.google.authorize_redirect(redirect_uri)


@bp.route("/authorize")
def authorize():
    token = oauth.google.authorize_access_token()
    user_info = oauth.google.get('https://www.googleapis.com/oauth2/v2/userinfo').json()
    
    google_id = str(user_info['id'])
    email = user_info['email'].strip().lower()

    user = User.query.filter(func.lower(User.email) == email).first()

    if user is None:
        invite = Invitation.query.filter(
            func.lower(Invitation.email) == email,
            Invitation.is_active.is_(True),
            Invitation.expires_at >= datetime.utcnow(),
        ).first()

        if invite is None:
            flash('Este e-mail não possui convite válido para entrar no sistema.', 'danger')
            return redirect(url_for('main.login'))

        user = User(
            google_id=google_id,
            email=email,
            name=user_info.get('name'),
            profile_pic=user_info.get('picture'),
            role=invite.role or 'user',
            is_active=True,
        )
        db.session.add(user)
        invite.is_active = False
        invite.used_at = datetime.utcnow()

    else:
        if not bool(getattr(user, 'is_active', True)):
            flash('Sua conta ainda não está liberada para acesso.', 'danger')
            return redirect(url_for('main.login'))

        user.google_id = google_id
        user.name = user.name or user_info.get('name')
        user.profile_pic = user.profile_pic or user_info.get('picture')
    
    db.session.commit()
    login_user(user, remember=True)
    return redirect(url_for('main.index'))

@bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Você foi desconectado.", "info")
    return redirect(url_for('main.login'))


@bp.route('/admin/invites', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_invites():
    form = InviteForm()

    if form.validate_on_submit():
        invite = Invitation(
            token=secrets.token_urlsafe(24),
            email=(form.email.data or '').strip().lower() or None,
            role=form.role.data,
            expires_at=datetime.utcnow() + timedelta(days=form.expires_days.data or 7),
            created_by_id=current_user.id,
        )
        db.session.add(invite)
        db.session.commit()
        flash('Convite gerado com sucesso.', 'success')
        return redirect(url_for('main.admin_invites'))

    invites = Invitation.query.order_by(Invitation.created_at.desc()).all()
    users = User.query.order_by(User.created_at.desc()).all()
    return render_template('admin_invites.html', form=form, invites=invites, users=users, now=datetime.utcnow())


@bp.route('/admin/invites/<int:invite_id>/revoke', methods=['POST'])
@login_required
@admin_required
def revoke_invite(invite_id):
    invite = Invitation.query.get_or_404(invite_id)
    invite.is_active = False
    db.session.commit()
    flash('Convite revogado.', 'success')
    return redirect(url_for('main.admin_invites'))


@bp.route('/admin/users/<int:user_id>/toggle-active', methods=['POST'])
@login_required
@admin_required
def toggle_user_active(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('Você não pode desativar sua própria conta.', 'danger')
        return redirect(url_for('main.admin_invites'))

    user.is_active = not bool(user.is_active)
    db.session.commit()
    flash('Status do usuário atualizado.', 'success')
    return redirect(url_for('main.admin_invites'))


@bp.route('/admin/users/<int:user_id>/role', methods=['POST'])
@login_required
@admin_required
def update_user_role(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('Você não pode alterar o próprio nível de acesso.', 'danger')
        return redirect(url_for('main.admin_invites'))

    new_role = (request.form.get('role') or 'user').strip().lower()
    if new_role not in {'user', 'operator', 'admin'}:
        abort(400)

    user.role = new_role
    db.session.commit()
    flash('Nível de acesso atualizado.', 'success')
    return redirect(url_for('main.admin_invites'))

# --- ROTAS DA APLICAÇÃO ---

@bp.route('/', methods=['GET', 'POST'])
@login_required
def index():
    parametro_hoje = get_parametros_for_date(current_user, date.today())

    if request.method == 'POST':
        if not parametro_hoje:
            flash('Cadastre os parâmetros do veículo primeiro.', 'danger')
            return redirect(url_for('main.cadastro'))

        form_type = request.form.get('form_type')
        data_str = request.form.get('data')
        data_obj = datetime.strptime(data_str, '%Y-%m-%d').date()

        lancamento_diario = LancamentoDiario.query.filter_by(data=data_obj, user_id=current_user.id).first()
        if not lancamento_diario:
            lancamento_diario = LancamentoDiario(data=data_obj, km_rodado=0, user_id=current_user.id)
            db.session.add(lancamento_diario)
            db.session.flush() 

        if form_type == 'desempenho':
            km_rodado_str = (request.form.get('kmRodado') or '').strip()
            km_rodado = max(int(float(km_rodado_str.replace(',', '.'))), 0) if km_rodado_str else 0
            lancamento_diario.km_rodado = km_rodado
            km_anterior = _ultimo_km_conhecido(current_user, data_obj, lancamento_diario.id)
            if km_anterior is not None:
                lancamento_diario.km_atual = km_anterior + km_rodado
            # (Sua lógica de faturamento que já funciona, permanece aqui)
            valores = request.form.getlist('faturamentoValor')
            tipos = request.form.getlist('faturamentoTipo')
            fontes = request.form.getlist('faturamentoFonte')
            fontes_outro = request.form.getlist('faturamentoFonteOutro')
            for i in range(len(valores)):
                valor_str = valores[i].strip()
                if not valor_str or float(valor_str) <= 0: continue
                fonte_final = 'N/A'
                if tipos[i] == 'App':
                    fonte_selecionada = fontes.pop(0) if fontes else ''
                    if fonte_selecionada == 'Outro': fonte_final = fontes_outro.pop(0).strip() or 'Outro'
                    else: fonte_final = fonte_selecionada
                else: fonte_final = 'Dinheiro'
                db.session.add(Faturamento(
                    valor=float(valor_str), tipo=tipos[i], fonte=fonte_final,
                    data=data_obj, user_id=current_user.id, lancamento_id=lancamento_diario.id,
                    origem='desempenho'
                ))
            flash(f'Dados de desempenho salvos com sucesso!', 'success')

        elif form_type in ['custo', 'avulso']:
            if form_type == 'avulso':
                valores_fat = request.form.getlist('faturamentoValor')
                tipos_fat = request.form.getlist('faturamentoTipo')
                fontes_fat = request.form.getlist('faturamentoFonte')
                fontes_outro_fat = request.form.getlist('faturamentoFonteOutro')
                for i in range(len(valores_fat)):
                    valor_str = valores_fat[i].strip()
                    if not valor_str or float(valor_str) <= 0: continue
                    fonte_final = 'N/A'
                    if tipos_fat[i] == 'App':
                        fonte_selecionada = fontes_fat.pop(0) if fontes_fat else ''
                        if fonte_selecionada == 'Outro': fonte_final = fontes_outro_fat.pop(0).strip() or 'Outro'
                        else: fonte_final = fonte_selecionada
                    else: fonte_final = 'Dinheiro'
                    db.session.add(Faturamento(
                        valor=float(valor_str), tipo=tipos_fat[i], fonte=fonte_final,
                        data=data_obj, user_id=current_user.id, lancamento_id=lancamento_diario.id,
                        origem='avulso'
                    ))

            # CORREÇÃO: Implementa a lógica para salvar custos variáveis
            custo_descricoes = request.form.getlist('custoDescricao')
            custo_categorias = request.form.getlist('custoCategoria')
            new_category_names = request.form.getlist('newCategoryName')
            custo_valores = request.form.getlist('custoValor')
            
            new_category_iterator = iter(new_category_names)

            for i in range(len(custo_valores)):
                valor_str = custo_valores[i].strip().replace(',', '.')
                if not valor_str or float(valor_str) <= 0:
                    continue

                categoria_id_str = custo_categorias[i]
                categoria_id_final = None

                if categoria_id_str == 'add_new_category':
                    novo_nome_categoria = next(new_category_iterator, '').strip()
                    if novo_nome_categoria:
                        existente = CategoriaCusto.query.filter(func.lower(CategoriaCusto.nome) == func.lower(novo_nome_categoria)).first()
                        if existente:
                            categoria_id_final = existente.id
                        else:
                            nova_cat_obj = CategoriaCusto(nome=novo_nome_categoria)
                            db.session.add(nova_cat_obj)
                            db.session.flush()
                            categoria_id_final = nova_cat_obj.id
                elif categoria_id_str.isdigit():
                    categoria_id_final = int(categoria_id_str)
                
                if categoria_id_final:
                    novo_custo_variavel = CustoVariavel(
                        descricao=custo_descricoes[i].strip(),
                        valor=float(valor_str),
                        data=data_obj,
                        user_id=current_user.id,
                        categoria_id=categoria_id_final,
                        lancamento_id=lancamento_diario.id
                    )
                    db.session.add(novo_custo_variavel)

            if form_type == 'avulso':
                flash(f'Lançamentos avulsos salvos com sucesso!', 'success')
            else:
                flash(f'Custos variáveis salvos com sucesso!', 'success')

        db.session.commit()
        return redirect(url_for('main.index'))

    # --- Lógica para carregar a página (método GET) ---
    categorias = CategoriaCusto.query.order_by(CategoriaCusto.nome).all()
    hoje = date.today().strftime('%Y-%m-%d')
    return render_template(
        'index.html', parametro=parametro_hoje, categorias=categorias,
        hoje=hoje
    )


@bp.route('/custos', methods=['GET', 'POST'])
@login_required
def custos():
    custo_form = CustoForm()
    if 'submit_custo' in request.form and custo_form.validate_on_submit():
        novo_custo = Custo(user_id=current_user.id)
        _aplicar_campos_custo(novo_custo, custo_form)
        db.session.add(novo_custo)
        db.session.commit()
        flash('Custo recorrente adicionado com sucesso!', 'success')
        return redirect(url_for('main.custos'))

    custos = Custo.query.filter_by(user_id=current_user.id).all()
    return render_template('custos.html', title='Custos Recorrentes', form=custo_form, custos=custos)


@bp.route("/custos/delete/<int:custo_id>", methods=['GET'])
@login_required
def delete_custo(custo_id):
    custo = Custo.query.get_or_404(custo_id)
    # Adicionar verificação de permissão se necessário
    db.session.delete(custo)
    db.session.commit()
    flash('Custo excluído com sucesso.', 'success')
    return redirect(url_for('main.custos'))


@bp.route('/custos/delete_definicao/<int:custo_id>', methods=['POST'])
@login_required
def delete_definicao_custo(custo_id):
    custo = Custo.query.get_or_404(custo_id)
    db.session.delete(custo)
    db.session.commit()
    flash('Definição de custo excluída!', 'success')
    return redirect(url_for('main.cadastro'))


@bp.route('/custos/edit_definicao/<int:custo_id>', methods=['GET', 'POST'])
@login_required
def edit_definicao_custo(custo_id):
    custo = Custo.query.get_or_404(custo_id)
    if custo.user_id != current_user.id:
        abort(403)
    
    form = CustoForm(obj=custo)
    if request.method == 'GET':
        form.mes_inicio.data = (custo.data_inicio or date.today()).strftime('%Y-%m')

    if form.validate_on_submit():
        _aplicar_campos_custo(custo, form)
        _remover_registros_fora_periodo(custo)
        db.session.commit()
        flash('Definição de custo atualizada com sucesso!', 'success')
        # CORREÇÃO: Redireciona para a página correta
        return redirect(url_for('main.cadastro'))

    # Se a validação falhar, renderiza o template de edição novamente
    return render_template('edit_definicao_custo.html', form=form, custo=custo, title='Editar Custo')


def _get_safe_day_for_cost(day):
    try:
        return int(day)
    except (ValueError, TypeError):
        return 1


def _data_inicio_do_formulario(form, fallback=None):
    """Converte o campo AAAA-MM do formulário no primeiro dia do mês."""
    valor = (form.mes_inicio.data or '').strip()
    if valor:
        try:
            ano_str, mes_str = valor.split('-')[:2]
            return date(int(ano_str), int(mes_str), 1)
        except (ValueError, TypeError):
            pass
    base = fallback or date.today()
    return base.replace(day=1)


def _aplicar_campos_custo(custo, form):
    custo.nome = form.nome.data
    custo.valor = form.valor.data
    custo.dia_vencimento = form.dia_vencimento.data
    custo.observacao = form.observacao.data
    custo.tipo = form.tipo.data or 'fixo'
    custo.total_parcelas = form.total_parcelas.data if custo.tipo == 'parcelado' else None
    custo.data_inicio = _data_inicio_do_formulario(form, getattr(custo, 'data_inicio', None))


def _remover_registros_fora_periodo(custo):
    """Remove lançamentos automáticos que ficaram fora do prazo do custo."""
    if not custo.is_parcelado:
        return
    for registro in custo.registros.filter_by(pago=False).all():
        vencimento = registro.data_vencimento
        if not custo.ativo_em(vencimento.year, vencimento.month):
            db.session.delete(registro)


def _to_float(value_str):
    """Converte string para float, tratando vírgulas e valores vazios."""
    if not value_str or not isinstance(value_str, str):
        return 0.0
    try:
        return float(value_str.replace(',', '.'))
    except (ValueError, TypeError):
        return 0.0


_PALAVRAS_MANUTENCAO = (
    'oleo', 'filtro', 'pneu', 'freio', 'suspens', 'bateria', 'alinhamento',
    'balanceamento', 'manutenc', 'revis', 'mecanic', 'motor', 'embreagem',
    'amortecedor', 'vela', 'correia', 'radiador', 'escapamento', 'injec',
    'arrefec', 'cambio', 'transmiss', 'peca', 'oficina', 'funilaria', 'pintura',
)


def _normalizar_texto(texto):
    """Remove acentos e caixa para comparação de nomes de categoria."""
    normalizado = unicodedata.normalize('NFKD', texto or '')
    return ''.join(c for c in normalizado if not unicodedata.combining(c)).lower().strip()


def _categoria_e_manutencao(nome):
    normalizado = _normalizar_texto(nome)
    return any(palavra in normalizado for palavra in _PALAVRAS_MANUTENCAO)


def _registrar_historico_custo_km(user_id, tipo, valor, km_base=None, preco_litro=None, consumo=None):
    """Grava uma linha no histórico apenas quando o valor muda em relação ao último registro."""
    valor = float(valor or 0.0)
    if valor <= 0:
        return None

    ultimo = HistoricoCustoKm.query.filter_by(user_id=user_id, tipo=tipo).order_by(
        HistoricoCustoKm.id.desc()
    ).first()
    if ultimo and abs(float(ultimo.valor or 0.0) - valor) < 0.0005:
        return ultimo

    novo = HistoricoCustoKm(
        user_id=user_id, tipo=tipo, valor=valor, km_base=km_base,
        preco_litro=preco_litro, consumo=consumo
    )
    db.session.add(novo)
    return novo


@bp.route("/abastecimento", methods=['GET', 'POST'])
@login_required
def abastecimento():
    parametro_hoje = get_parametros_for_date(current_user, date.today())
    if not parametro_hoje:
        flash('Cadastre os parâmetros do veículo antes de lançar um abastecimento.', 'warning')
        return redirect(url_for('main.cadastro'))

    if request.method == 'POST':
        try:
            data_obj = datetime.strptime(request.form.get('data'), '%Y-%m-%d').date()
            km_atual = int(request.form.get('kmAtual'))
            
            litros_str = request.form.get('litros', '0').replace(',', '.')
            valor_litro_str = request.form.get('precoPorLitro', '0').replace(',', '.')
            valor_total_str = request.form.get('custoTotal', '0').replace(',', '.')

            litros = float(litros_str) if litros_str else 0.0
            valor_litro = float(valor_litro_str) if valor_litro_str else 0.0
            valor_total = float(valor_total_str) if valor_total_str else 0.0

            if valor_total == 0 and litros > 0 and valor_litro > 0:
                valor_total = round(litros * valor_litro, 2)
            
            tanque_cheio = 'tanqueCheio' in request.form
        except (ValueError, TypeError) as e:
            flash(f'Erro ao processar os dados do formulário. Verifique os valores inseridos. Detalhe: {e}', 'danger')
            return redirect(url_for('main.abastecimento'))

        tipo_combustivel_id_str = request.form.get('tipoCombustivel')
        novo_nome_combustivel = request.form.get('newCombustivelName', '').strip()
        tipo_combustivel_id_final = None

        if tipo_combustivel_id_str == 'add_new_combustivel':
            if not novo_nome_combustivel:
                flash('Digite o nome do novo tipo de combustível.', 'danger')
                return redirect(url_for('main.abastecimento'))
            
            existente = TipoCombustivel.query.filter(db.func.lower(TipoCombustivel.nome) == db.func.lower(novo_nome_combustivel)).first()
            if existente:
                tipo_combustivel_id_final = existente.id
            else:
                novo_tipo_obj = TipoCombustivel(nome=novo_nome_combustivel)
                db.session.add(novo_tipo_obj)
                db.session.flush()
                tipo_combustivel_id_final = novo_tipo_obj.id
        elif tipo_combustivel_id_str and tipo_combustivel_id_str.isdigit():
            tipo_combustivel_id_final = int(tipo_combustivel_id_str)

        novo_abastecimento = Abastecimento(
            data=data_obj,
            km_atual=km_atual,
            litros=litros,
            valor_litro=valor_litro,
            valor_total=valor_total,
            tanque_cheio=tanque_cheio,
            tipo_combustivel_id=tipo_combustivel_id_final,
            user_id=current_user.id
        )
        db.session.add(novo_abastecimento)
        db.session.commit()
        
        recalcular_medias(current_user.id)
        
        flash(f'Abastecimento de {litros:.2f}L salvo com sucesso!', 'success')
        return redirect(url_for('main.abastecimento'))

    tipos_combustivel = TipoCombustivel.query.order_by(TipoCombustivel.nome).all()
    hoje = date.today().strftime('%Y-%m-%d')

    recalcular_medias(current_user.id)

    historico_crescente = current_user.abastecimentos.order_by(Abastecimento.data.asc(), Abastecimento.km_atual.asc()).all()
    historico_final = list(reversed(historico_crescente))
    metricas = _metricas_combustivel(current_user, date.today().replace(day=1), date.today())

    return render_template('abastecimento.html', 
        parametro=parametro_hoje, 
        tipos_combustivel=tipos_combustivel, 
        hoje=hoje, 
        historico=historico_final,
        metricas=metricas
    )
    


@bp.route('/dashboard', methods=['GET', 'POST'])
@login_required
def dashboard():
    # --- 1. SETUP: DATA E PARÂMETROS ---
    today = date.today()
    year = request.args.get('year', today.year, type=int)
    month = request.args.get('month', today.month, type=int)
    _, last_day_of_month_num = calendar.monthrange(year, month)
    start_date_month = date(year, month, 1)
    end_date_month = date(year, month, last_day_of_month_num)

    parametro = get_parametros_for_date(current_user, min(end_date_month, today))
    if not parametro:
        flash('Por favor, configure seus parâmetros na página de cadastro primeiro.', 'warning')
        return redirect(url_for('main.cadastro'))

    # --- 2. SINCRONIZAÇÃO DE CUSTOS (Lógica robusta mantida) ---
    try:
        definicoes_custos_ativos = Custo.query.filter_by(user_id=current_user.id, is_active=True).all()
        for definicao in definicoes_custos_ativos:
            day_vencimento_correto = min(definicao.dia_vencimento, end_date_month.day)
            data_vencimento_correta = date(year, month, day_vencimento_correto)
            
            registros_no_mes = RegistroCusto.query.filter(
                RegistroCusto.custo_id == definicao.id,
                extract('year', RegistroCusto.data_vencimento) == year,
                extract('month', RegistroCusto.data_vencimento) == month
            ).all()

            # Custos parcelados só existem entre o mês inicial e a última parcela.
            if not definicao.ativo_em(year, month):
                for r in registros_no_mes:
                    if not r.pago:
                        db.session.delete(r)
                continue

            registro_principal = None
            registros_a_remover = []
            for r in registros_no_mes:
                if registro_principal is None:
                    registro_principal = r
                else:
                    registros_a_remover.append(r)
            for r in registros_a_remover:
                if not r.pago:
                    db.session.delete(r)

            if registro_principal is None:
                db.session.add(RegistroCusto(
                    data_vencimento=data_vencimento_correta, valor=definicao.valor,
                    user_id=current_user.id, custo_id=definicao.id))
            elif not registro_principal.pago:
                registro_principal.data_vencimento = data_vencimento_correta
                registro_principal.valor = definicao.valor
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(f'Ocorreu um erro ao sincronizar os custos: {e}', 'danger')

    # --- 2.5 SINCRONIZAÇÃO DE RECEITAS ---
    try:
        definicoes_receitas_ativas = Receita.query.filter_by(user_id=current_user.id, is_active=True).all()
        for definicao in definicoes_receitas_ativas:
            day_recebimento_correto = min(definicao.dia_recebimento, end_date_month.day)
            data_recebimento_correta = date(year, month, day_recebimento_correto)
            
            registros_no_mes = RegistroReceita.query.filter(
                RegistroReceita.receita_id == definicao.id,
                extract('year', RegistroReceita.data_recebimento_esperada) == year,
                extract('month', RegistroReceita.data_recebimento_esperada) == month
            ).all()

            registro_principal = None
            registros_a_remover = []
            for r in registros_no_mes:
                if registro_principal is None:
                    registro_principal = r
                else:
                    registros_a_remover.append(r)
            for r in registros_a_remover:
                if not r.recebido:
                    db.session.delete(r)

            if registro_principal is None:
                db.session.add(RegistroReceita(
                    data_recebimento_esperada=data_recebimento_correta, valor=definicao.valor,
                    user_id=current_user.id, receita_id=definicao.id))
            elif not registro_principal.recebido:
                registro_principal.data_recebimento_esperada = data_recebimento_correta
                registro_principal.valor = definicao.valor
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(f'Ocorreu um erro ao sincronizar as receitas: {e}', 'danger')

    # --- 3. CÁLCULOS FINANCEIROS DO MÊS (LÓGICA CORRIGIDA) ---
    faturamento_bruto_real_mes = db.session.query(func.sum(Faturamento.valor)).filter(Faturamento.user_id == current_user.id, Faturamento.data.between(start_date_month, end_date_month)).scalar() or 0.0
    abastecimentos_mes = db.session.query(func.sum(Abastecimento.valor_total)).filter(Abastecimento.user_id == current_user.id, Abastecimento.data.between(start_date_month, end_date_month)).scalar() or 0.0
    custos_variaveis_mes = db.session.query(func.sum(CustoVariavel.valor)).filter(CustoVariavel.user_id == current_user.id, CustoVariavel.data.between(start_date_month, end_date_month)).scalar() or 0.0
    
    registros_custos_mes = RegistroCusto.query.join(Custo).filter(RegistroCusto.user_id == current_user.id, Custo.is_active == True, RegistroCusto.data_vencimento.between(start_date_month, end_date_month)).all()
    custos_fixos_pagos_mes = sum(rc.valor for rc in registros_custos_mes if rc.pago)
    custos_fixos_total_mes = sum(rc.valor for rc in registros_custos_mes)
    
    registros_receitas_mes = RegistroReceita.query.join(Receita).filter(RegistroReceita.user_id == current_user.id, Receita.is_active == True, RegistroReceita.data_recebimento_esperada.between(start_date_month, end_date_month)).all()
    receitas_fixas_recebidas_mes = sum(rr.valor for rr in registros_receitas_mes if rr.recebido)
    receitas_fixas_total_mes = sum(rr.valor or 0.0 for rr in registros_receitas_mes)
    faturamento_lancado_mes = float(faturamento_bruto_real_mes or 0.0)
    receita_total_mes = faturamento_lancado_mes + float(receitas_fixas_total_mes or 0.0)

    # Adiciona as receitas recorrentes recebidas no faturamento bruto
    faturamento_bruto_real_mes += receitas_fixas_recebidas_mes

    # CORREÇÃO DO SALDO ATUAL: Garante que todos os custos (variáveis, abastecimento e fixos pagos) sejam debitados.
    saldo_atual_real = faturamento_bruto_real_mes - custos_variaveis_mes - abastecimentos_mes - custos_fixos_pagos_mes

    # Painel Receita x Despesas: usa as receitas fixas cadastradas + lançamentos do mês
    # e considera todas as despesas previstas (pagas ou não).
    despesas_total_mes = (
        float(custos_variaveis_mes or 0.0)
        + float(abastecimentos_mes or 0.0)
        + float(custos_fixos_total_mes or 0.0)
    )
    cobertura_despesas_mes = float(receita_total_mes or 0.0) - despesas_total_mes
    valor_faltante_despesas = max(-cobertura_despesas_mes, 0.0)
    valor_sobra_despesas = max(cobertura_despesas_mes, 0.0)

    # --- 4. CÁLCULO DE METAS E PROJEÇÕES (LÓGICA CORRIGIDA) ---
    meta_mensal_configurada = 0
    if (parametro.dias_trabalho_semana or 0) > 0:
        if parametro.periodicidade_meta == 'diaria': meta_mensal_configurada = (parametro.meta_faturamento or 0) * (parametro.dias_trabalho_semana * 4)
        elif parametro.periodicidade_meta == 'semanal': meta_mensal_configurada = (parametro.meta_faturamento or 0) * 4
        else: meta_mensal_configurada = parametro.meta_faturamento or 0
    
    # CORREÇÃO DA PROJEÇÃO DE LUCRO: Lógica ajustada para metas líquidas e brutas.
    if parametro.tipo_meta == 'liquida':
        # Se a meta é LÍQUIDA, a projeção de lucro é a própria meta.
        projecao_lucro_operacional = meta_mensal_configurada
    else: # Se a meta é 'bruta'
        # Se a meta é BRUTA, subtraímos todos os custos do mês (fixos, variáveis e combustível).
        projecao_lucro_operacional = meta_mensal_configurada - custos_variaveis_mes - abastecimentos_mes - custos_fixos_total_mes

    # --- 5. CÁLCULO DE METAS DO DIA/SEMANA (SEG A DOM) ---
    param_hoje = get_parametros_for_date(current_user, today) or parametro

    data_inicio_calculos = start_date_month - timedelta(days=start_date_month.weekday())
    faturamento_por_data_rows = db.session.query(
        Faturamento.data,
        func.sum(Faturamento.valor)
    ).filter(
        Faturamento.user_id == current_user.id,
        Faturamento.data.between(data_inicio_calculos, end_date_month)
    ).group_by(Faturamento.data).all()
    faturamento_por_data = {row[0]: float(row[1] or 0.0) for row in faturamento_por_data_rows}

    def _calcular_meta_esperada_dia(data_alvo, parametro_dia):
        if not parametro_dia:
            return 0.0

        meta_faturamento = float(parametro_dia.meta_faturamento or 0.0)
        dias_trabalho = int(parametro_dia.dias_trabalho_semana or 0)

        if parametro_dia.periodicidade_meta != 'semanal' or dias_trabalho <= 0:
            return meta_faturamento

        dias_trabalho = max(1, min(dias_trabalho, 7))
        meta_semanal = meta_faturamento
        meta_diaria = meta_semanal / dias_trabalho

        semana_inicio = data_alvo - timedelta(days=data_alvo.weekday())
        dias_ate_ontem = (data_alvo - semana_inicio).days

        meta_planejada_ate_ontem = 0.0
        faturamento_ate_ontem = 0.0

        for offset in range(dias_ate_ontem):
            dia = semana_inicio + timedelta(days=offset)
            if dia.weekday() < dias_trabalho:
                meta_planejada_ate_ontem += meta_diaria
            faturamento_ate_ontem += float(faturamento_por_data.get(dia, 0.0))

        if data_alvo.weekday() >= dias_trabalho:
            return 0.0

        restante_semana_antes_do_dia = max(meta_semanal - faturamento_ate_ontem, 0.0)
        if restante_semana_antes_do_dia <= 0:
            return 0.0

        saldo_acumulado = max(meta_planejada_ate_ontem - faturamento_ate_ontem, 0.0)
        meta_ajustada_dia = meta_diaria + saldo_acumulado

        return min(meta_ajustada_dia, restante_semana_antes_do_dia)

    meta_diaria_base = 0.0
    meta_ajustada_para_hoje = 0.0
    meta_restante_hoje = 0.0
    meta_excedente_hoje = 0.0
    meta_semanal = 0.0
    faturamento_semana_realizado = 0.0
    faturamento_aguardado_semana = 0.0
    meta_semana_atingida = False

    if param_hoje and param_hoje.periodicidade_meta == 'semanal' and (param_hoje.dias_trabalho_semana or 0) > 0:
        dias_trabalho_semana = max(1, min(int(param_hoje.dias_trabalho_semana or 0), 7))
        meta_semanal = float(param_hoje.meta_faturamento or 0.0)
        meta_diaria_base = (meta_semanal / dias_trabalho_semana) if dias_trabalho_semana > 0 else 0.0

        semana_atual_inicio = today - timedelta(days=today.weekday())

        for offset in range((today - semana_atual_inicio).days + 1):
            dia = semana_atual_inicio + timedelta(days=offset)
            faturamento_semana_realizado += float(faturamento_por_data.get(dia, 0.0))

        meta_ajustada_para_hoje = _calcular_meta_esperada_dia(today, param_hoje)
        faturamento_hoje = float(faturamento_por_data.get(today, 0.0))
        meta_restante_hoje = max(meta_ajustada_para_hoje - faturamento_hoje, 0.0)
        meta_excedente_hoje = max(faturamento_hoje - meta_ajustada_para_hoje, 0.0)

        faturamento_aguardado_semana = max(meta_semanal - faturamento_semana_realizado, 0.0)
        meta_semana_atingida = faturamento_aguardado_semana <= 0
    else:
        param_ontem = get_parametros_for_date(current_user, today - timedelta(days=1)) or param_hoje
        meta_diaria_base = (param_hoje.meta_faturamento if param_hoje else 0) or 0.0
        meta_diaria_ontem = (param_ontem.meta_faturamento if param_ontem else 0) or 0.0
        faturamento_ontem = db.session.query(func.sum(Faturamento.valor)).filter(
            Faturamento.user_id == current_user.id,
            Faturamento.data == (today - timedelta(days=1))
        ).scalar() or 0.0
        faturamento_hoje = db.session.query(func.sum(Faturamento.valor)).filter(
            Faturamento.user_id == current_user.id,
            Faturamento.data == today
        ).scalar() or 0.0

        saldo_dia_anterior = float(faturamento_ontem) - float(meta_diaria_ontem)
        meta_ajustada_para_hoje = max(float(meta_diaria_base) - saldo_dia_anterior, 0.0)
        meta_restante_hoje = max(meta_ajustada_para_hoje - float(faturamento_hoje), 0.0)
        meta_excedente_hoje = max(float(faturamento_hoje) - meta_ajustada_para_hoje, 0.0)

        meta_semanal = 0.0
        faturamento_semana_realizado = 0.0
        faturamento_aguardado_semana = 0.0
        meta_semana_atingida = (meta_restante_hoje <= 0)

    # --- 6. INDICADORES OPERACIONAIS E PROJEÇÕES ---
    km_mes = float(db.session.query(func.sum(LancamentoDiario.km_rodado)).filter(
        LancamentoDiario.user_id == current_user.id,
        LancamentoDiario.data.between(start_date_month, end_date_month)
    ).scalar() or 0.0)

    metricas_combustivel = _metricas_combustivel(current_user, start_date_month, end_date_month)

    faturamento_desempenho_mes = float(db.session.query(func.sum(Faturamento.valor)).filter(
        Faturamento.user_id == current_user.id,
        Faturamento.origem == 'desempenho',
        Faturamento.data.between(start_date_month, end_date_month)
    ).scalar() or 0.0)

    categorias_manutencao_ids = [
        categoria.id for categoria in CategoriaCusto.query.all()
        if _categoria_e_manutencao(categoria.nome)
    ]
    custo_manutencao_total = 0.0
    if categorias_manutencao_ids:
        custo_manutencao_total = float(db.session.query(func.sum(CustoVariavel.valor)).filter(
            CustoVariavel.user_id == current_user.id,
            CustoVariavel.categoria_id.in_(categorias_manutencao_ids)
        ).scalar() or 0.0)

    km_total_historico = float(db.session.query(func.sum(LancamentoDiario.km_rodado)).filter(
        LancamentoDiario.user_id == current_user.id
    ).scalar() or 0.0)

    custo_combustivel_por_km = float(metricas_combustivel['custo_por_km'])
    custo_manutencao_por_km = (
        custo_manutencao_total / km_total_historico
    ) if km_total_historico > 0 else 0.0
    custo_variavel_total_por_km = custo_combustivel_por_km + custo_manutencao_por_km

    dias_trabalho_semana = int(parametro.dias_trabalho_semana or 0)
    if dias_trabalho_semana > 0:
        dias_uteis_mes = sum(
            1 for dia_num in range(1, last_day_of_month_num + 1)
            if date(year, month, dia_num).weekday() < dias_trabalho_semana
        )
    else:
        dias_uteis_mes = last_day_of_month_num

    mes_em_andamento = start_date_month <= today <= end_date_month
    if not mes_em_andamento:
        dias_decorridos = dias_uteis_mes if end_date_month < today else 0
    elif dias_trabalho_semana > 0:
        dias_decorridos = sum(
            1 for dia_num in range(1, today.day + 1)
            if date(year, month, dia_num).weekday() < dias_trabalho_semana
        )
    else:
        dias_decorridos = today.day

    dias_restantes = max(dias_uteis_mes - dias_decorridos, 0)
    divisor = max(dias_decorridos, 1)

    faturamento_rides_mes = faturamento_lancado_mes

    if mes_em_andamento and dias_decorridos > 0:
        projecao_faturamento_rides = (faturamento_rides_mes / divisor) * dias_uteis_mes
        projecao_km = (km_mes / divisor) * dias_uteis_mes
        if metricas_combustivel['consumo_recente'] > 0 and metricas_combustivel['preco_recente_litro'] > 0:
            projecao_combustivel = (
                projecao_km / metricas_combustivel['consumo_recente']
            ) * metricas_combustivel['preco_recente_litro']
        else:
            projecao_combustivel = (float(abastecimentos_mes) / divisor) * dias_uteis_mes
        projecao_custos_variaveis = (float(custos_variaveis_mes) / divisor) * dias_uteis_mes
    else:
        projecao_faturamento_rides = faturamento_rides_mes
        projecao_km = km_mes
        projecao_combustivel = float(abastecimentos_mes)
        projecao_custos_variaveis = float(custos_variaveis_mes)

    projecao_faturamento_total = projecao_faturamento_rides + receitas_fixas_total_mes
    projecao_resultado = (
        projecao_faturamento_total
        - projecao_combustivel
        - projecao_custos_variaveis
        - float(custos_fixos_total_mes)
    )

    receita_por_km = (faturamento_desempenho_mes / km_mes) if km_mes > 0 else 0.0
    custo_variavel_por_km = (
        (float(abastecimentos_mes) + float(custos_variaveis_mes)) / km_mes
    ) if km_mes > 0 else 0.0
    margem_por_km = receita_por_km - custo_variavel_por_km
    resultado_por_km = (
        (
            float(faturamento_bruto_real_mes)
            - float(abastecimentos_mes)
            - float(custos_variaveis_mes)
            - float(custos_fixos_pagos_mes)
        ) / km_mes
    ) if km_mes > 0 else 0.0

    if margem_por_km > 0:
        ponto_equilibrio_km = float(custos_fixos_total_mes) / margem_por_km
        ponto_equilibrio_receita = float(custos_fixos_total_mes) * receita_por_km / margem_por_km
        km_faltantes_equilibrio = max(ponto_equilibrio_km - km_mes, 0.0)
    else:
        ponto_equilibrio_km = None
        ponto_equilibrio_receita = None
        km_faltantes_equilibrio = None

    meta_restante_mes = max(float(meta_mensal_configurada) - float(faturamento_bruto_real_mes), 0.0)
    if receita_por_km > 0:
        km_necessarios_meta = max(float(meta_mensal_configurada) - receitas_fixas_total_mes, 0.0) / receita_por_km
        km_faltantes_meta = max(km_necessarios_meta - km_mes, 0.0)
    else:
        km_necessarios_meta = None
        km_faltantes_meta = None

    meta_diaria_necessaria = (meta_restante_mes / dias_restantes) if dias_restantes > 0 else meta_restante_mes
    pct_meta_atingida = (
        float(faturamento_bruto_real_mes) / float(meta_mensal_configurada) * 100.0
    ) if meta_mensal_configurada else 0.0
    pct_combustivel_faturamento = (
        float(abastecimentos_mes) / float(faturamento_bruto_real_mes) * 100.0
    ) if faturamento_bruto_real_mes else 0.0

    valor_km_meta = float(parametro.valor_km_meta or 0.0)
    valor_km_minimo = float(parametro.valor_km_minimo or 0.0)
    if valor_km_meta > 0 and receita_por_km >= valor_km_meta:
        cor_valor_km = 'success'
    elif valor_km_minimo > 0 and receita_por_km >= valor_km_minimo:
        cor_valor_km = 'warning'
    else:
        cor_valor_km = 'danger'

    operacional = {
        'km_mes': km_mes,
        'media_diaria_km': (km_mes / divisor),
        'dias_uteis_mes': dias_uteis_mes,
        'dias_decorridos': dias_decorridos,
        'dias_restantes': dias_restantes,
        'receita_por_km': receita_por_km,
        'custo_variavel_por_km': custo_variavel_por_km,
        'margem_por_km': margem_por_km,
        'resultado_por_km': resultado_por_km,
        'cor_valor_km': cor_valor_km,
        'valor_km_meta': valor_km_meta,
        'valor_km_minimo': valor_km_minimo,
        'ponto_equilibrio_km': ponto_equilibrio_km,
        'ponto_equilibrio_receita': ponto_equilibrio_receita,
        'km_faltantes_equilibrio': km_faltantes_equilibrio,
        'km_necessarios_meta': km_necessarios_meta,
        'km_faltantes_meta': km_faltantes_meta,
        'meta_restante_mes': meta_restante_mes,
        'meta_diaria_necessaria': meta_diaria_necessaria,
        'pct_meta_atingida': pct_meta_atingida,
        'pct_combustivel_faturamento': pct_combustivel_faturamento,
        'projecao_faturamento_rides': projecao_faturamento_rides,
        'projecao_faturamento_total': projecao_faturamento_total,
        'projecao_combustivel': projecao_combustivel,
        'projecao_custos_variaveis': projecao_custos_variaveis,
        'projecao_km': projecao_km,
        'projecao_resultado': projecao_resultado,
        'receitas_fixas_total_mes': receitas_fixas_total_mes,
        'custo_combustivel_mes': float(abastecimentos_mes),
        'custo_variavel_mes': float(custos_variaveis_mes),
        'faturamento_desempenho_mes': faturamento_desempenho_mes,
        'custo_combustivel_por_km': custo_combustivel_por_km,
        'custo_manutencao_por_km': custo_manutencao_por_km,
        'custo_manutencao_total': custo_manutencao_total,
        'custo_variavel_total_por_km': custo_variavel_total_por_km,
        'km_total_historico': km_total_historico,
        'mes_em_andamento': mes_em_andamento,
    }
    operacional.update(metricas_combustivel)

    try:
        _registrar_historico_custo_km(
            current_user.id, 'combustivel', custo_combustivel_por_km,
            preco_litro=metricas_combustivel['preco_recente_litro'],
            consumo=metricas_combustivel['consumo_recente']
        )
        _registrar_historico_custo_km(
            current_user.id, 'manutencao', custo_manutencao_por_km,
            km_base=km_total_historico
        )
        db.session.commit()
    except Exception:
        db.session.rollback()

    historico_custo_km = HistoricoCustoKm.query.filter_by(user_id=current_user.id).order_by(
        HistoricoCustoKm.id.desc()
    ).limit(8).all()
    historico_custo_km.reverse()
    operacional['historico_custo_km'] = historico_custo_km

    # --- 7. EXTRATO DIÁRIO (Lógica de cores revisada) ---
    extrato_diario = current_user.lancamentos_diarios.filter(LancamentoDiario.data.between(start_date_month, end_date_month)).order_by(LancamentoDiario.data.desc()).all()

    for dia in extrato_diario:
        dia.km_rodado = dia.km_rodado or 0
        param_dia = get_parametros_for_date(current_user, dia.data)
        meta_do_dia = _calcular_meta_esperada_dia(dia.data, param_dia)
        faturamento_desempenho_total = db.session.query(func.sum(Faturamento.valor)).filter(
            Faturamento.lancamento_id == dia.id,
            Faturamento.origem == 'desempenho'
        ).scalar() or 0.0
        valor_km = (faturamento_desempenho_total / dia.km_rodado) if dia.km_rodado > 0 else 0
        
        cor_km = 'danger' 
        if param_dia and param_dia.valor_km_meta and valor_km >= param_dia.valor_km_meta:
            cor_km = 'success'
        elif param_dia and param_dia.valor_km_minimo and valor_km >= param_dia.valor_km_minimo:
            cor_km = 'warning'
        
        consumo_dia = metricas_combustivel['consumo_recente'] or metricas_combustivel['consumo_geral']
        preco_dia = metricas_combustivel['preco_recente_litro'] or metricas_combustivel['preco_medio_litro']
        custo_combustivel_dia = 0.0
        if consumo_dia > 0 and preco_dia > 0 and dia.km_rodado:
            custo_combustivel_dia = (dia.km_rodado / consumo_dia) * preco_dia

        dia.faturamento_realizado = dia.faturamento_total
        dia.faturamento_desempenho_total = faturamento_desempenho_total
        dia.meta_esperada = meta_do_dia
        dia.valor_km = valor_km
        dia.cor_km = cor_km
        dia.custo_combustivel_estimado = custo_combustivel_dia
        dia.liquido_dia = dia.faturamento_total - custo_combustivel_dia - dia.custos_variaveis_total

    liquido_mes_estimado = sum(d.liquido_dia for d in extrato_diario)

    # --- 8. RENDER TEMPLATE ---
    return render_template(
        'dashboard.html', title='Dashboard Financeiro', parametro=parametro,
        operacional=operacional,
        meta_restante_hoje=meta_restante_hoje, meta_excedente_hoje=meta_excedente_hoje,
        meta_hoje_atingida=(meta_restante_hoje <= 0),
        meta_ajustada_para_hoje=meta_ajustada_para_hoje, meta_diaria_base=meta_diaria_base,
        meta_semanal=meta_semanal, faturamento_semana_realizado=faturamento_semana_realizado,
        faturamento_aguardado_semana=faturamento_aguardado_semana, meta_semana_atingida=meta_semana_atingida,
        faturamento_bruto_real_mes=faturamento_bruto_real_mes, saldo_atual_real=saldo_atual_real,
        meta_mensal_bruta=meta_mensal_configurada, projecao_lucro_operacional=projecao_lucro_operacional,
        extrato_diario=extrato_diario, registros_custos=registros_custos_mes,
        registros_receitas=registros_receitas_mes, liquido_mes_estimado=liquido_mes_estimado,
        custos_fixos_total=custos_fixos_total_mes, current_month=month,
        despesas_total_mes=despesas_total_mes,
        receita_total_mes=receita_total_mes,
        receitas_fixas_total_mes=receitas_fixas_total_mes,
        faturamento_lancado_mes=faturamento_lancado_mes,
        cobertura_despesas=cobertura_despesas_mes,
        valor_faltante_despesas=valor_faltante_despesas,
        valor_sobra_despesas=valor_sobra_despesas,
        current_year=year, form=CustoForm(), receita_form=ReceitaForm()
    )






@bp.route('/custos/toggle_active/<int:custo_id>', methods=['POST'])
@login_required
def toggle_custo_active(custo_id):
    custo = Custo.query.get_or_404(custo_id)
    if custo.user_id != current_user.id:
        abort(403) # Proíbe o usuário de modificar custos de outras pessoas

    custo.is_active = not custo.is_active
    db.session.commit()

    status = "ativo" if custo.is_active else "inativo"
    flash(f'O custo recorrente "{custo.nome}" foi marcado como {status}.', 'success')
    return redirect(url_for('main.cadastro'))



@bp.route("/categorias", methods=['GET', 'POST'])
@login_required
def categorias():
    if request.method == 'POST':
        nome_categoria = request.form.get('nome_categoria')
        if nome_categoria:
            existente = CategoriaCusto.query.filter_by(nome=nome_categoria).first()
            if not existente:
                nova_categoria = CategoriaCusto(nome=nome_categoria)
                db.session.add(nova_categoria)
                db.session.commit()
                flash('Categoria adicionada com sucesso!', 'success')
            else:
                flash('Essa categoria já existe.', 'warning')
        return redirect(url_for('main.categorias'))
    
    todas_categorias = CategoriaCusto.query.order_by(CategoriaCusto.nome).all()
    return render_template('categorias.html', categorias=todas_categorias)

@bp.route('/cadastro', methods=['GET', 'POST'])
@login_required
def cadastro():
    parametro_ativo = get_parametros_for_date(current_user, date.today())
    custo_form = CustoForm()
    receita_form = ReceitaForm()
    has_abastecimentos = Abastecimento.query.filter_by(user_id=current_user.id).first() is not None

    if request.method == 'POST':
        # --- LÓGICA PARA SALVAR CUSTOS RECORRENTES (FIXOS) ---
        if 'submit_custo' in request.form and custo_form.validate_on_submit():
            custo_id = request.form.get('custo_id')
            
            # MODO DE EDIÇÃO: Se um custo_id foi enviado
            if custo_id:
                custo_para_editar = Custo.query.get(custo_id)
                if custo_para_editar and custo_para_editar.user_id == current_user.id:
                    _aplicar_campos_custo(custo_para_editar, custo_form)
                    _remover_registros_fora_periodo(custo_para_editar)
                    db.session.commit()
                    flash('Custo recorrente atualizado com sucesso!', 'success')
                else:
                    flash('Erro ao atualizar: Custo não encontrado ou permissão negada.', 'danger')
            
            # MODO DE CRIAÇÃO: Se nenhum custo_id foi enviado
            else:
                novo_custo = Custo(user_id=current_user.id)
                _aplicar_campos_custo(novo_custo, custo_form)
                db.session.add(novo_custo)
                db.session.commit()
                flash('Novo custo recorrente adicionado com sucesso!', 'success')
            
            return redirect(url_for('main.cadastro'))

        # --- LÓGICA PARA SALVAR RECEITAS RECORRENTES ---
        elif 'submit_receita' in request.form and receita_form.validate_on_submit():
            receita_id = request.form.get('receita_id')
            
            if receita_id:
                receita_para_editar = Receita.query.get(receita_id)
                if receita_para_editar and receita_para_editar.user_id == current_user.id:
                    receita_para_editar.nome = receita_form.nome.data
                    receita_para_editar.valor = receita_form.valor.data
                    receita_para_editar.dia_recebimento = receita_form.dia_recebimento.data
                    receita_para_editar.observacao = receita_form.observacao.data
                    db.session.commit()
                    flash('Receita recorrente atualizada com sucesso!', 'success')
                else:
                    flash('Erro ao atualizar: Receita não encontrada ou permissão negada.', 'danger')
            else:
                nova_receita = Receita(
                    nome=receita_form.nome.data,
                    valor=receita_form.valor.data,
                    dia_recebimento=receita_form.dia_recebimento.data,
                    observacao=receita_form.observacao.data,
                    user_id=current_user.id
                )
                db.session.add(nova_receita)
                db.session.commit()
                flash('Nova receita recorrente adicionada com sucesso!', 'success')
            
            return redirect(url_for('main.cadastro'))

        # --- LÓGICA PARA SALVAR PARÂMETROS (Preservada) ---
        elif 'meta_faturamento' in request.form:
            # (Sua lógica existente para salvar parâmetros do veículo, que já funciona, está aqui)
            def to_float(val_str): return float(val_str.replace(',', '.').strip() or 0.0) if val_str else 0.0
            def to_int(val_str): return int(val_str.strip() or 0) if val_str else 0
            form_data = {
                'modelo_carro': request.form.get('modelo_carro', '').strip(),
                'placa_carro': request.form.get('placa_carro', '').strip(),
                'dias_trabalho_semana': to_int(request.form.get('dias_trabalho_semana')),
                'meta_faturamento': to_float(request.form.get('meta_faturamento')),
                'valor_km_minimo': to_float(request.form.get('valor_km_minimo')),
                'valor_km_meta': to_float(request.form.get('valor_km_meta')),
                'periodicidade_meta': request.form.get('periodicidade_meta'),
                'tipo_meta': request.form.get('tipo_meta')
            }
            if not has_abastecimentos:
                 form_data['km_atual'] = to_int(request.form.get('km_atual'))
                 form_data['media_consumo'] = to_float(request.form.get('media_consumo'))

            is_changed = False
            if not parametro_ativo: is_changed = True
            else:
                for key, form_value in form_data.items():
                    db_value = getattr(parametro_ativo, key)
                    if isinstance(form_value, (int, float)):
                        if float(db_value or 0.0) != float(form_value): is_changed = True; break
                    else: 
                        if (db_value or '') != (form_value or ''): is_changed = True; break
            
            if not is_changed:
                flash('Nenhuma alteração detectada nos parâmetros.', 'info')
                return redirect(url_for('main.cadastro'))

            today = date.today()
            if parametro_ativo:
                parametro_ativo.end_date = today - timedelta(days=1)
                if has_abastecimentos:
                    form_data['km_atual'] = parametro_ativo.km_atual
                    form_data['media_consumo'] = parametro_ativo.media_consumo

            novo_parametro = Parametros(user_id=current_user.id, start_date=today, end_date=None, **form_data)
            db.session.add(novo_parametro)
            
            try:
                db.session.commit()
                flash('Parâmetros salvos com sucesso!', 'success')
            except Exception as e:
                db.session.rollback()
                flash(f'Erro ao salvar os parâmetros: {e}', 'danger')
            return redirect(url_for('main.cadastro'))

    # --- Lógica para carregar a página (método GET) ---
    custos_cadastrados = Custo.query.filter_by(user_id=current_user.id).order_by(Custo.nome).all()
    receitas_cadastradas = Receita.query.filter_by(user_id=current_user.id).order_by(Receita.nome).all()
    return render_template(
        'cadastro.html', title='Cadastros e Parâmetros', parametro=parametro_ativo, 
        custos=custos_cadastrados, custo_form=custo_form,
        receitas=receitas_cadastradas, receita_form=receita_form, is_initial_setup=(not has_abastecimentos)
    )




def _ultimo_km_conhecido(user, data_referencia, lancamento_id_excluir=None):
    candidatos = []

    consulta = user.lancamentos_diarios.filter(
        LancamentoDiario.km_atual.isnot(None),
        LancamentoDiario.data <= data_referencia,
    )
    if lancamento_id_excluir:
        consulta = consulta.filter(LancamentoDiario.id != lancamento_id_excluir)
    ultimo_lancamento = consulta.order_by(
        LancamentoDiario.data.desc(), LancamentoDiario.km_atual.desc()
    ).first()
    if ultimo_lancamento:
        candidatos.append(ultimo_lancamento.km_atual)

    ultimo_abastecimento = user.abastecimentos.filter(
        Abastecimento.data <= data_referencia
    ).order_by(Abastecimento.data.desc(), Abastecimento.km_atual.desc()).first()
    if ultimo_abastecimento:
        candidatos.append(ultimo_abastecimento.km_atual)

    tem_abastecimento = Abastecimento.query.filter_by(user_id=user.id).first() is not None
    parametro = get_parametros_for_date(user, data_referencia)
    if not tem_abastecimento and parametro and parametro.km_atual:
        candidatos.append(parametro.km_atual)

    return max(candidatos) if candidatos else None


def _segmentos_consumo(abastecimentos):
    segmentos = []
    ultimo_cheio = None
    litros_parciais = 0.0

    for abastecimento in abastecimentos:
        if abastecimento.tanque_cheio:
            if ultimo_cheio is not None:
                km_rodados = abastecimento.km_atual - ultimo_cheio.km_atual
                litros_consumidos = litros_parciais + (abastecimento.litros or 0.0)
                if km_rodados > 0 and litros_consumidos > 0:
                    segmentos.append({
                        'abastecimento': abastecimento,
                        'km': float(km_rodados),
                        'litros': float(litros_consumidos),
                        'media': km_rodados / litros_consumidos,
                        'data_fim': abastecimento.data,
                    })
            ultimo_cheio = abastecimento
            litros_parciais = 0.0
        else:
            litros_parciais += abastecimento.litros or 0.0

    return segmentos


def _trechos_abastecimento(abastecimentos):
    trechos = []
    for anterior, atual in zip(abastecimentos, abastecimentos[1:]):
        km_rodados = atual.km_atual - anterior.km_atual
        litros = atual.litros or 0.0
        if km_rodados > 0 and litros > 0:
            trechos.append({
                'abastecimento': atual,
                'km': float(km_rodados),
                'litros': float(litros),
                'media': km_rodados / litros,
                'data_fim': atual.data,
                'tanque_cheio': bool(atual.tanque_cheio and anterior.tanque_cheio),
            })
    return trechos


def _media_ponderada_segmentos(segmentos):
    km_total = sum(s['km'] for s in segmentos)
    litros_total = sum(s['litros'] for s in segmentos)
    return (km_total / litros_total) if litros_total > 0 else 0.0


def recalcular_medias(user_id):
    user = User.query.get(user_id)
    if not user:
        return

    abastecimentos = user.abastecimentos.order_by(
        Abastecimento.data.asc(), Abastecimento.km_atual.asc(), Abastecimento.id.asc()
    ).all()

    for abastecimento in abastecimentos:
        abastecimento.media_consumo_calculada = None

    trechos = _trechos_abastecimento(abastecimentos)
    for trecho in trechos:
        trecho['abastecimento'].media_consumo_calculada = trecho['media']

    segmentos = _segmentos_consumo(abastecimentos)
    for segmento in segmentos:
        segmento['abastecimento'].media_consumo_calculada = segmento['media']

    total_km = sum(s['km'] for s in segmentos)
    total_litros = sum(s['litros'] for s in segmentos)
    if total_litros <= 0:
        total_km = sum(t['km'] for t in trechos)
        total_litros = sum(t['litros'] for t in trechos)

    parametro_ativo = get_parametros_for_date(user, date.today())
    if parametro_ativo:
        if total_litros > 0:
            parametro_ativo.media_consumo = total_km / total_litros
        km_conhecidos = [a.km_atual for a in abastecimentos]
        km_conhecidos += [
            l.km_atual
            for l in user.lancamentos_diarios.filter(LancamentoDiario.km_atual.isnot(None)).all()
        ]
        if km_conhecidos:
            parametro_ativo.km_atual = max(km_conhecidos)

    db.session.commit()


def _metricas_combustivel(user, start_date=None, end_date=None):
    metricas = {
        'tem_dados': False,
        'consumo_geral': 0.0,
        'consumo_recente': 0.0,
        'variacao_consumo': 0.0,
        'preco_medio_litro': 0.0,
        'preco_recente_litro': 0.0,
        'litros_mes': 0.0,
        'custo_mes': 0.0,
        'consumo_mes': 0.0,
        'origem_consumo': '',
        'litros_ultimo': 0.0,
        'km_desde_ultimo': 0.0,
        'autonomia_total': 0.0,
        'autonomia_restante': 0.0,
        'pct_autonomia': 0.0,
        'custo_por_km': 0.0,
    }

    abastecimentos = user.abastecimentos.order_by(
        Abastecimento.data.asc(), Abastecimento.km_atual.asc(), Abastecimento.id.asc()
    ).all()
    if not abastecimentos:
        return metricas

    metricas['tem_dados'] = True
    trechos = _trechos_abastecimento(abastecimentos)
    segmentos = _segmentos_consumo(abastecimentos)

    if segmentos:
        metricas['consumo_geral'] = _media_ponderada_segmentos(segmentos)
        metricas['origem_consumo'] = 'cheio'
    else:
        metricas['consumo_geral'] = _media_ponderada_segmentos(trechos)
        if trechos:
            metricas['origem_consumo'] = 'parcial'

    consumo_recente = _media_ponderada_segmentos(segmentos[-3:])
    if consumo_recente <= 0:
        consumo_recente = _media_ponderada_segmentos(trechos[-3:])
    if consumo_recente <= 0:
        consumo_recente = metricas['consumo_geral']

    if consumo_recente <= 0:
        parametro = get_parametros_for_date(user, date.today())
        consumo_informado = float(getattr(parametro, 'media_consumo', 0.0) or 0.0) if parametro else 0.0
        if consumo_informado > 0:
            consumo_recente = consumo_informado
            metricas['consumo_geral'] = consumo_informado
            metricas['origem_consumo'] = 'informado'

    metricas['consumo_recente'] = consumo_recente
    if metricas['consumo_geral'] > 0:
        metricas['variacao_consumo'] = (
            (metricas['consumo_recente'] - metricas['consumo_geral']) / metricas['consumo_geral'] * 100.0
        )

    litros_total = sum(a.litros or 0.0 for a in abastecimentos)
    custo_total = sum(a.valor_total or 0.0 for a in abastecimentos)
    if litros_total > 0:
        metricas['preco_medio_litro'] = custo_total / litros_total

    ultimos = abastecimentos[-5:]
    litros_recentes = sum(a.litros or 0.0 for a in ultimos)
    custo_recente = sum(a.valor_total or 0.0 for a in ultimos)
    metricas['preco_recente_litro'] = (
        custo_recente / litros_recentes
    ) if litros_recentes > 0 else metricas['preco_medio_litro']

    consumo_projecao = metricas['consumo_recente'] or metricas['consumo_geral']
    if consumo_projecao > 0:
        metricas['custo_por_km'] = metricas['preco_recente_litro'] / consumo_projecao

    ultimo = abastecimentos[-1]
    litros_ultimo = float(ultimo.litros or 0.0)
    km_desde_ultimo = float(db.session.query(func.sum(LancamentoDiario.km_rodado)).filter(
        LancamentoDiario.user_id == user.id,
        LancamentoDiario.data > ultimo.data,
    ).scalar() or 0.0)
    metricas['litros_ultimo'] = litros_ultimo
    metricas['km_desde_ultimo'] = km_desde_ultimo

    if consumo_projecao > 0 and litros_ultimo > 0:
        autonomia_total = litros_ultimo * consumo_projecao
        metricas['autonomia_total'] = autonomia_total
        metricas['autonomia_restante'] = max(autonomia_total - km_desde_ultimo, 0.0)
        if autonomia_total > 0:
            metricas['pct_autonomia'] = min(
                metricas['autonomia_restante'] / autonomia_total * 100.0, 100.0
            )

    if start_date and end_date:
        abastecimentos_mes = [a for a in abastecimentos if start_date <= a.data <= end_date]
        metricas['litros_mes'] = sum(a.litros or 0.0 for a in abastecimentos_mes)
        metricas['custo_mes'] = sum(a.valor_total or 0.0 for a in abastecimentos_mes)
        segmentos_mes = [s for s in segmentos if start_date <= s['data_fim'] <= end_date]
        trechos_mes = [t for t in trechos if start_date <= t['data_fim'] <= end_date]
        if segmentos_mes:
            metricas['consumo_mes'] = _media_ponderada_segmentos(segmentos_mes)
        elif trechos_mes:
            metricas['consumo_mes'] = _media_ponderada_segmentos(trechos_mes)
        else:
            metricas['consumo_mes'] = consumo_projecao

    return metricas



# --- TOGGLE PAGO ---
@bp.route('/custo/toggle_pago/<int:registro_id>', methods=['POST'])
@login_required
def toggle_pago(registro_id):
    registro = RegistroCusto.query.get_or_404(registro_id)
    if registro.user_id != current_user.id:
        abort(403)
    
    registro.pago = not registro.pago
    registro.data_pagamento = date.today() if registro.pago else None
    db.session.commit()

    status = "pago" if registro.pago else "pendente"
    flash(f'Custo "{registro.custo.nome}" marcado como {status}.', 'success')
    
    year = registro.data_vencimento.year
    month = registro.data_vencimento.month
    return redirect(url_for('main.dashboard', year=year, month=month))

# --- TOGGLE RECEBIDO ---
@bp.route('/receita/toggle_recebido/<int:registro_id>', methods=['POST'])
@login_required
def toggle_recebido(registro_id):
    registro = RegistroReceita.query.get_or_404(registro_id)
    if registro.user_id != current_user.id:
        abort(403)
    
    registro.recebido = not registro.recebido
    registro.data_recebimento = date.today() if registro.recebido else None
    db.session.commit()

    status = "recebido" if registro.recebido else "pendente"
    flash(f'Receita "{registro.receita.nome}" marcada como {status}.', 'success')
    
    year = registro.data_recebimento_esperada.year
    month = registro.data_recebimento_esperada.month
    return redirect(url_for('main.dashboard', year=year, month=month))

@bp.route('/receita/delete_definicao/<int:receita_id>', methods=['POST'])
@login_required
def delete_definicao_receita(receita_id):
    receita = Receita.query.get_or_404(receita_id)
    db.session.delete(receita)
    db.session.commit()
    flash('Definição de receita excluída!', 'success')
    return redirect(url_for('main.cadastro'))

@bp.route('/receita/edit_definicao/<int:receita_id>', methods=['GET', 'POST'])
@login_required
def edit_definicao_receita(receita_id):
    receita = Receita.query.get_or_404(receita_id)
    if receita.user_id != current_user.id:
        abort(403)
    
    form = ReceitaForm(obj=receita)
    if form.validate_on_submit():
        receita.nome = form.nome.data
        receita.valor = form.valor.data
        receita.dia_recebimento = form.dia_recebimento.data
        receita.observacao = form.observacao.data
        db.session.commit()
        flash('Definição de receita atualizada com sucesso!', 'success')
        return redirect(url_for('main.cadastro'))

    return render_template('edit_definicao_receita.html', form=form, receita=receita, title='Editar Receita')

@bp.route('/receita/toggle_active/<int:receita_id>', methods=['POST'])
@login_required
def toggle_receita_active(receita_id):
    receita = Receita.query.get_or_404(receita_id)
    if receita.user_id != current_user.id:
        abort(403)

    receita.is_active = not receita.is_active
    db.session.commit()

    status = "ativa" if receita.is_active else "inativa"
    flash(f'A receita recorrente "{receita.nome}" foi marcada como {status}.', 'success')
    return redirect(url_for('main.cadastro'))




# --- FUNÇÃO AUXILIAR ---
def get_safe_day(year, month, day):
    """Retorna o último dia do mês se o dia for inválido."""
    _, last_day = calendar.monthrange(year, month)
    return min(day, last_day)


def get_parametros_for_date(user, target_date):
    """
    Busca o conjunto de parâmetros que estava ativo para o usuário em uma data específica.
    """
    if isinstance(target_date, datetime):
        target_date = target_date.date()

    parametros = user.parametros.filter(
        Parametros.start_date <= target_date,
        (Parametros.end_date == None) | (Parametros.end_date >= target_date)
    ).order_by(Parametros.start_date.desc()).first()
    
    return parametros


def get_parametros_for_date(user, target_date):
    """
    Busca o conjunto de parâmetros que estava ativo para o usuário em uma data específica.
    """
    if isinstance(target_date, datetime):
        target_date = target_date.date()

    # Busca o registro de parâmetro cuja data de início é anterior ou igual à data alvo,
    # e cuja data final é nula (ativo) ou posterior à data alvo.
    parametros = user.parametros.filter(
        Parametros.start_date <= target_date,
        (Parametros.end_date == None) | (Parametros.end_date >= target_date)
    ).order_by(Parametros.start_date.desc()).first()
    
    return parametros


@bp.route('/relatorios', methods=['GET'])
@login_required
def relatorios():
    import json
    from datetime import date, timedelta
    
    periodo = request.args.get('periodo', 'mes_atual')
    hoje = date.today()
    
    if periodo == 'mes_atual':
        start_date = date(hoje.year, hoje.month, 1)
        _, last_day = calendar.monthrange(hoje.year, hoje.month)
        end_date = date(hoje.year, hoje.month, last_day)
    elif periodo == 'mes_anterior':
        first_day_this_month = date(hoje.year, hoje.month, 1)
        last_day_prev_month = first_day_this_month - timedelta(days=1)
        start_date = date(last_day_prev_month.year, last_day_prev_month.month, 1)
        end_date = last_day_prev_month
    elif periodo == 'semana_atual':
        start_date = hoje - timedelta(days=hoje.weekday()) # Monday
        end_date = start_date + timedelta(days=6) # Sunday
    elif periodo == 'personalizado':
        sd_str = request.args.get('start_date')
        ed_str = request.args.get('end_date')
        try:
            start_date = datetime.strptime(sd_str, '%Y-%m-%d').date()
            end_date = datetime.strptime(ed_str, '%Y-%m-%d').date()
        except:
            start_date = date(hoje.year, hoje.month, 1)
            end_date = hoje
    else:
        start_date = date(hoje.year, hoje.month, 1)
        end_date = hoje
        
    parametro = get_parametros_for_date(current_user, min(end_date, hoje))

    # --- SQL Queries ---
    faturamentos = Faturamento.query.filter(
        Faturamento.user_id == current_user.id,
        Faturamento.data.between(start_date, end_date)
    ).all()
    faturamento_total = sum(f.valor for f in faturamentos)
    
    abastecimentos = Abastecimento.query.filter(
        Abastecimento.user_id == current_user.id,
        Abastecimento.data.between(start_date, end_date)
    ).all()
    abastecimento_total = sum(a.valor_total for a in abastecimentos)
    
    custos_var = CustoVariavel.query.filter(
        CustoVariavel.user_id == current_user.id,
        CustoVariavel.data.between(start_date, end_date)
    ).all()
    custo_var_total = sum(c.valor for c in custos_var)
    
    registros_custos = RegistroCusto.query.join(Custo).filter(
        RegistroCusto.user_id == current_user.id,
        Custo.is_active == True,
        RegistroCusto.data_vencimento.between(start_date, end_date)
    ).all()
    custo_fixo_total = sum(rc.valor for rc in registros_custos if rc.pago)
    
    custo_total = abastecimento_total + custo_var_total + custo_fixo_total
    lucro_liquido = faturamento_total - custo_total
    
    delta_days = (end_date - start_date).days
    
    labels = []
    faturamento_diario = []
    custos_diarios = []
    lucro_diario = []
    
    if delta_days <= 60:
        for i in range(delta_days + 1):
            dia_atual = start_date + timedelta(days=i)
            labels.append(dia_atual.strftime('%d/%m'))
            
            fat_dia = sum(f.valor for f in faturamentos if f.data == dia_atual)
            abast_dia = sum(a.valor_total for a in abastecimentos if a.data == dia_atual)
            cv_dia = sum(c.valor for c in custos_var if c.data == dia_atual)
            cf_dia = sum(rc.valor for rc in registros_custos if rc.data_vencimento == dia_atual and rc.pago)
            
            custo_dia = abast_dia + cv_dia + cf_dia
            
            faturamento_diario.append(round(fat_dia, 2))
            custos_diarios.append(round(custo_dia, 2))
            lucro_diario.append(round(fat_dia - custo_dia, 2))
    else:
        dict_agrupado = {}
        for d in range(delta_days + 1):
            dia_atual = start_date + timedelta(days=d)
            k = dia_atual.strftime('%m/%Y')
            if k not in dict_agrupado:
                dict_agrupado[k] = {'fat': 0, 'custo': 0}
        
        for f in faturamentos: 
            k = f.data.strftime('%m/%Y')
            if k in dict_agrupado: dict_agrupado[k]['fat'] += f.valor
        for a in abastecimentos: 
            k = a.data.strftime('%m/%Y')
            if k in dict_agrupado: dict_agrupado[k]['custo'] += a.valor_total
        for c in custos_var: 
            k = c.data.strftime('%m/%Y')
            if k in dict_agrupado: dict_agrupado[k]['custo'] += c.valor
        for rc in registros_custos: 
            if rc.pago: 
                k = rc.data_vencimento.strftime('%m/%Y')
                if k in dict_agrupado: dict_agrupado[k]['custo'] += rc.valor
            
        for k, vals in dict_agrupado.items():
            labels.append(k)
            faturamento_diario.append(round(vals['fat'], 2))
            custos_diarios.append(round(vals['custo'], 2))
            lucro_diario.append(round(vals['fat'] - vals['custo'], 2))
            
    meta_esperada = 0
    if parametro and parametro.meta_faturamento:
        if parametro.periodicidade_meta == 'diaria':
            dias_uteis = min(delta_days + 1, parametro.dias_trabalho_semana * 4) # fallback aproximado
            meta_esperada = parametro.meta_faturamento * dias_uteis
        elif parametro.periodicidade_meta == 'semanal':
            semanas = (delta_days + 1) / 7.0
            meta_esperada = parametro.meta_faturamento * semanas
        else:
            meses = (delta_days + 1) / 30.0
            meta_esperada = parametro.meta_faturamento * meses

    meta_atingida_perc = 0
    if meta_esperada > 0:
        if parametro.tipo_meta == 'liquida':
            meta_atingida_perc = (lucro_liquido / meta_esperada) * 100
        else:
            meta_atingida_perc = (faturamento_total / meta_esperada) * 100
            
    return render_template(
        'relatorios.html', 
        periodo=periodo,
        start_date=start_date.strftime('%Y-%m-%d'),
        end_date=end_date.strftime('%Y-%m-%d'),
        faturamento_total=faturamento_total,
        abastecimento_total=abastecimento_total,
        custo_var_total=custo_var_total,
        custo_fixo_total=custo_fixo_total,
        custo_total=custo_total,
        lucro_liquido=lucro_liquido,
        meta_esperada=meta_esperada,
        meta_atingida_perc=meta_atingida_perc,
        labels=json.dumps(labels),
        faturamento_diario=json.dumps(faturamento_diario),
        custos_diarios=json.dumps(custos_diarios),
        lucro_diario=json.dumps(lucro_diario)
    )


@bp.route("/voos")
@login_required
def voos():
    from .voos import obter_painel_voos

    forcar = request.args.get('atualizar') == '1'
    painel = obter_painel_voos(forcar=forcar)
    return render_template("voos.html", **painel)
