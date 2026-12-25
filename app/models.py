from flask import current_app
from . import db
from datetime import datetime, date
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

# --- AUTH MODELS ---
class User(UserMixin, db.Model):
    __tablename__ = 'user'
    id = db.Column(db.Integer, primary_key=True)
    google_id = db.Column(db.String(30), unique=True, nullable=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=True)
    name = db.Column(db.String(100), nullable=True)
    profile_pic = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    role = db.Column(db.String(20), default='user', nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=True)

    parametros = db.relationship('Parametros', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    custos = db.relationship('Custo', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    registros_custo = db.relationship('RegistroCusto', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    receitas = db.relationship('Receita', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    registros_receita = db.relationship('RegistroReceita', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    lancamentos_diarios = db.relationship('LancamentoDiario', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    faturamentos = db.relationship('Faturamento', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    custos_variaveis = db.relationship('CustoVariavel', backref='user', lazy='dynamic', cascade="all, delete-orphan")
    abastecimentos = db.relationship('Abastecimento', backref='user', lazy='dynamic', cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        admin_emails = {
            email.strip().lower()
            for email in current_app.config.get('ADMIN_EMAILS', [])
            if email and email.strip()
        }
        user_email = (self.email or '').strip().lower()
        if admin_emails:
            return (self.role or 'user') == 'admin' or user_email in admin_emails
        return (self.role or 'user') == 'admin' or self.id == 1


class Invitation(db.Model):
    __tablename__ = 'invitation'
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), nullable=True, index=True)
    role = db.Column(db.String(20), default='user', nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)

    created_by = db.relationship('User', foreign_keys=[created_by_id])

# --- APP MODELS ---
class Parametros(db.Model):
    __tablename__ = 'parametros'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    
    start_date = db.Column(db.Date, nullable=False, default=date.today)
    end_date = db.Column(db.Date, nullable=True)

    modelo_carro = db.Column(db.String(100))
    placa_carro = db.Column(db.String(20))
    km_atual = db.Column(db.Integer, default=0)
    media_consumo = db.Column(db.Float, default=0.0)
    meta_faturamento = db.Column(db.Float)
    periodicidade_meta = db.Column(db.String(20))
    tipo_meta = db.Column(db.String(20))
    dias_trabalho_semana = db.Column(db.Integer)
    valor_km_minimo = db.Column(db.Float, default=0.0)
    valor_km_meta = db.Column(db.Float, default=0.0)

class CategoriaCusto(db.Model):
    __tablename__ = 'categoria_custo'
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(100), unique=True, nullable=False)
    custos_variaveis = db.relationship('CustoVariavel', backref='categoria', lazy='dynamic')

class LancamentoDiario(db.Model):
    __tablename__ = 'lancamento_diario'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    data = db.Column(db.Date, nullable=False, index=True)
    km_atual = db.Column(db.Integer, nullable=True)
    km_rodado = db.Column(db.Integer, default=0)
    faturamentos = db.relationship('Faturamento', backref='lancamento', lazy='dynamic', cascade="all, delete-orphan")
    custos_variaveis = db.relationship('CustoVariavel', backref='lancamento', lazy='dynamic', cascade="all, delete-orphan")

    @property
    def faturamento_total(self):
        return sum(f.valor for f in self.faturamentos)

    @property
    def custos_variaveis_total(self):
        return sum(c.valor for c in self.custos_variaveis)

class Faturamento(db.Model):
    __tablename__ = 'faturamento'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    lancamento_id = db.Column(db.Integer, db.ForeignKey('lancamento_diario.id'), nullable=True)
    data = db.Column(db.Date, nullable=False, index=True)
    valor = db.Column(db.Float, nullable=False)
    tipo = db.Column(db.String(50), nullable=False)
    fonte = db.Column(db.String(100))
    origem = db.Column(db.String(20), nullable=False, default='desempenho')

class CustoVariavel(db.Model):
    __tablename__ = 'custo_variavel'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    lancamento_id = db.Column(db.Integer, db.ForeignKey('lancamento_diario.id'), nullable=True)
    categoria_id = db.Column(db.Integer, db.ForeignKey('categoria_custo.id'), nullable=False)
    data = db.Column(db.Date, nullable=False, index=True)
    descricao = db.Column(db.String(200), nullable=False)
    valor = db.Column(db.Float, nullable=False)

class TipoCombustivel(db.Model):
    __tablename__ = 'tipo_combustivel'
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(50), unique=True, nullable=False)
    abastecimentos = db.relationship('Abastecimento', backref='tipo_combustivel', lazy='dynamic')

class Abastecimento(db.Model):
    __tablename__ = 'abastecimento'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    data = db.Column(db.Date, nullable=False, index=True)
    km_atual = db.Column(db.Integer, nullable=False)
    litros = db.Column(db.Float, nullable=False)
    valor_litro = db.Column(db.Float)
    valor_total = db.Column(db.Float, nullable=False)
    tanque_cheio = db.Column(db.Boolean, default=False)
    tipo_combustivel_id = db.Column(db.Integer, db.ForeignKey('tipo_combustivel.id'), nullable=True)
    media_consumo_calculada = db.Column(db.Float, nullable=True)

class HistoricoCustoKm(db.Model):
    __tablename__ = 'historico_custo_km'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    tipo = db.Column(db.String(20), nullable=False)
    valor = db.Column(db.Float, nullable=False, default=0.0)
    km_base = db.Column(db.Float, nullable=True)
    preco_litro = db.Column(db.Float, nullable=True)
    consumo = db.Column(db.Float, nullable=True)
    data_registro = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

class Custo(db.Model):
    __tablename__ = 'custo'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    valor = db.Column(db.Float, nullable=False)
    dia_vencimento = db.Column(db.Integer, nullable=False)
    observacao = db.Column(db.Text, nullable=True)
    alerta_dias = db.Column(db.Integer, default=7)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    tipo = db.Column(db.String(20), nullable=False, default='fixo')
    total_parcelas = db.Column(db.Integer, nullable=True)
    data_inicio = db.Column(db.Date, nullable=False, default=date.today)
    registros = db.relationship('RegistroCusto', backref='custo', lazy='dynamic', cascade="all, delete-orphan")

    @property
    def is_parcelado(self):
        return self.tipo == 'parcelado' and (self.total_parcelas or 0) > 0

    def _deslocar_mes(self, meses):
        base = (self.data_inicio or date.today()).replace(day=1)
        indice = base.year * 12 + (base.month - 1) + meses
        return date(indice // 12, indice % 12 + 1, 1)

    @property
    def mes_ultima_parcela(self):
        if not self.is_parcelado:
            return None
        return self._deslocar_mes(int(self.total_parcelas) - 1)

    def ativo_em(self, ano, mes):
        referencia = date(ano, mes, 1)
        inicio = (self.data_inicio or date.today()).replace(day=1)
        if referencia < inicio:
            return False
        ultima = self.mes_ultima_parcela
        if ultima and referencia > ultima:
            return False
        return True

    def numero_parcela_em(self, ano, mes):
        if not self.is_parcelado or not self.ativo_em(ano, mes):
            return None
        inicio = (self.data_inicio or date.today()).replace(day=1)
        referencia = date(ano, mes, 1)
        return (referencia.year - inicio.year) * 12 + (referencia.month - inicio.month) + 1

    @property
    def parcela_atual(self):
        hoje = date.today()
        return self.numero_parcela_em(hoje.year, hoje.month)

    @property
    def iniciado(self):
        inicio = (self.data_inicio or date.today()).replace(day=1)
        return inicio <= date.today().replace(day=1)

    @property
    def encerrado(self):
        ultima = self.mes_ultima_parcela
        return bool(ultima and date.today().replace(day=1) > ultima)

class RegistroCusto(db.Model):
    __tablename__ = 'registro_custo'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    custo_id = db.Column(db.Integer, db.ForeignKey('custo.id'), nullable=False, index=True)
    data_vencimento = db.Column(db.Date, nullable=False, index=True)
    valor = db.Column(db.Float, nullable=False)
    pago = db.Column(db.Boolean, default=False, nullable=False)
    data_pagamento = db.Column(db.Date, nullable=True)
    metodo_pagamento = db.Column(db.String(50), nullable=True)
    observacao = db.Column(db.Text, nullable=True)
    __table_args__ = (db.UniqueConstraint('custo_id', 'data_vencimento', name='_custo_vencimento_uc'),)

class Receita(db.Model):
    __tablename__ = 'receita'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    valor = db.Column(db.Float, nullable=False)
    dia_recebimento = db.Column(db.Integer, nullable=False)
    observacao = db.Column(db.Text, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    registros = db.relationship('RegistroReceita', backref='receita', lazy='dynamic', cascade="all, delete-orphan")

class RegistroReceita(db.Model):
    __tablename__ = 'registro_receita'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    receita_id = db.Column(db.Integer, db.ForeignKey('receita.id'), nullable=False, index=True)
    data_recebimento_esperada = db.Column(db.Date, nullable=False, index=True)
    valor = db.Column(db.Float, nullable=False)
    recebido = db.Column(db.Boolean, default=False, nullable=False)
    data_recebimento = db.Column(db.Date, nullable=True)
    observacao = db.Column(db.Text, nullable=True)
    __table_args__ = (db.UniqueConstraint('receita_id', 'data_recebimento_esperada', name='_receita_recebimento_uc'),)


class CacheVoos(db.Model):
    __tablename__ = 'cache_voos'
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(50), unique=True, nullable=False)
    conteudo = db.Column(db.Text, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class RequisicaoApiVoos(db.Model):
    __tablename__ = 'requisicao_api_voos'
    id = db.Column(db.Integer, primary_key=True)
    fonte = db.Column(db.String(30), nullable=False)
    requisitado_em = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
