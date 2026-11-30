from datetime import date, datetime
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, BooleanField, SubmitField, IntegerField, FloatField, DateField, TextAreaField, SelectField, HiddenField
from wtforms.validators import DataRequired, Email, EqualTo, ValidationError, NumberRange, Optional
from app.models import User

class LoginForm(FlaskForm):
    email = StringField('E-mail', validators=[DataRequired(), Email()])
    password = PasswordField('Senha', validators=[DataRequired()])
    remember_me = BooleanField('Lembrar-me')
    submit = SubmitField('Entrar')


class BootstrapAdminForm(FlaskForm):
    email = StringField('E-mail do admin', validators=[DataRequired(), Email()])
    password = PasswordField('Senha', validators=[DataRequired()])
    password2 = PasswordField('Repita a Senha', validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Criar admin inicial')

    def validate_email(self, email):
        user = User.query.filter_by(email=email.data.strip().lower()).first()
        if user is not None:
            raise ValidationError('Este e-mail já está sendo utilizado.')

class RegistrationForm(FlaskForm):
    email = StringField('E-mail', validators=[DataRequired(), Email()])
    password = PasswordField('Senha', validators=[DataRequired()])
    password2 = PasswordField(
        'Repita a Senha', validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Registrar')

    def validate_email(self, email):
        user = User.query.filter_by(email=email.data).first()
        if user is not None:
            raise ValidationError('Este e-mail já está sendo utilizado.')


class InviteForm(FlaskForm):
    email = StringField('E-mail convidado', validators=[Optional(), Email()])
    role = SelectField(
        'Nível de acesso',
        choices=[('user', 'Usuário'), ('operator', 'Operador'), ('admin', 'Administrador')],
        validators=[DataRequired()]
    )
    expires_days = IntegerField('Validade do convite (dias)', default=7, validators=[DataRequired(), NumberRange(min=1, max=365)])
    submit = SubmitField('Gerar convite')

class CustoForm(FlaskForm):
    nome = StringField('Nome do Custo', validators=[DataRequired()])
    valor = FloatField('Valor (R$/mês)', validators=[DataRequired(), NumberRange(min=0)])
    dia_vencimento = IntegerField('Dia do Vencimento (1-31)', validators=[DataRequired(), NumberRange(min=1, max=31)])
    alerta_dias = IntegerField('Alerta (dias antes)', default=7, validators=[DataRequired(), NumberRange(min=0)])
    tipo = SelectField(
        'Tipo do Custo',
        choices=[
            ('fixo', 'Custo Fixo (sem prazo para acabar)'),
            ('parcelado', 'Parcelado (número de parcelas)'),
        ],
        default='fixo',
        validators=[DataRequired()],
    )
    total_parcelas = IntegerField(
        'Número de Parcelas',
        validators=[Optional(), NumberRange(min=1, max=360)],
    )
    mes_inicio = StringField(
        'Mês da 1ª Cobrança',
        default=lambda: date.today().strftime('%Y-%m'),
        validators=[Optional()],
    )
    observacao = TextAreaField('Observações', validators=[Optional()])
    submit = SubmitField('Salvar Custo')

    def validate(self, extra_validators=None):
        if not super().validate(extra_validators=extra_validators):
            return False
        if self.tipo.data == 'parcelado' and not self.total_parcelas.data:
            self.total_parcelas.errors.append('Informe o número de parcelas do custo parcelado.')
            return False
        if self.mes_inicio.data:
            try:
                datetime.strptime(self.mes_inicio.data.strip(), '%Y-%m')
            except (ValueError, AttributeError):
                self.mes_inicio.errors.append('Informe o mês no formato AAAA-MM.')
                return False
        return True

class RegistroCustoForm(FlaskForm):
    registro_id = HiddenField('Registro ID', validators=[DataRequired()])
    pago = BooleanField('Pago')
    submit = SubmitField('Atualizar')

class ReceitaForm(FlaskForm):
    nome = StringField('Nome da Receita', validators=[DataRequired()])
    valor = FloatField('Valor Padrão (R$)', validators=[DataRequired(), NumberRange(min=0)])
    dia_recebimento = IntegerField('Dia do Recebimento (1-31)', validators=[DataRequired(), NumberRange(min=1, max=31)])
    observacao = TextAreaField('Observações', validators=[Optional()])
    submit = SubmitField('Salvar Receita')
