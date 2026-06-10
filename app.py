from flask import Flask, render_template, redirect, url_for, request, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
from functools import wraps
from pathlib import Path
import smtplib, ssl, secrets, imaplib, re, os, base64, html as html_lib
import email as email_lib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import sqlite3
try:
    import pdfplumber
    PDF_OK = True
except ImportError:
    PDF_OK = False
try:
    import urllib.request, urllib.parse, json as _json
    INTER_OK = True
except ImportError:
    INTER_OK = False

BASE_DIR = Path(__file__).parent

# Em produção (Railway) DATA_DIR aponta para o volume persistente (/data)
# Em desenvolvimento usa a pasta do projeto normalmente
_DATA = Path(os.environ.get('DATA_DIR', str(BASE_DIR)))
_DATA.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'nerds-libras-2026-xK9mP#qR')
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{_DATA / "nerds.db"}'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB upload máximo

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Faça login para acessar o sistema.'
login_manager.login_message_category = 'warning'


# ══════════════════════════════════════════════════════════
#  MODELS
# ══════════════════════════════════════════════════════════

class Usuario(UserMixin, db.Model):
    __tablename__ = 'usuarios'
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(80), unique=True, nullable=False)
    nome          = db.Column(db.String(120), nullable=False)
    senha_hash    = db.Column(db.String(256), nullable=False)
    nivel         = db.Column(db.String(20), default='admin')   # admin | viewer
    ativo         = db.Column(db.Boolean, default=True)
    criado_em     = db.Column(db.DateTime, default=datetime.utcnow)

    def set_senha(self, s):
        self.senha_hash = generate_password_hash(s)

    def check_senha(self, s):
        return check_password_hash(self.senha_hash, s)


class Cliente(db.Model):
    __tablename__ = 'clientes'
    id              = db.Column(db.Integer, primary_key=True)
    nome            = db.Column(db.String(120), nullable=False)
    cnpj            = db.Column(db.String(20),  default='')
    cidade          = db.Column(db.String(80),  default='')
    estado          = db.Column(db.String(2),   default='')
    iss_aliquota    = db.Column(db.Float, default=2.0)
    exige_certidoes = db.Column(db.Boolean, default=False)
    ativo           = db.Column(db.Boolean, default=True)


class Interprete(db.Model):
    __tablename__ = 'interpretes'
    id    = db.Column(db.Integer, primary_key=True)
    nome  = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), default='')
    pix   = db.Column(db.String(120), default='')
    banco = db.Column(db.String(80),  default='')
    ativo = db.Column(db.Boolean, default=True)


class NotaFiscal(db.Model):
    __tablename__ = 'notas_fiscais'
    id              = db.Column(db.Integer, primary_key=True)
    numero          = db.Column(db.String(10), unique=True, nullable=False)
    cliente_id      = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    cliente         = db.relationship('Cliente', backref='notas')
    valor           = db.Column(db.Float, nullable=False, default=0)
    imposto_pct     = db.Column(db.Float, default=11.5)
    data_emissao    = db.Column(db.Date)
    data_envio      = db.Column(db.Date)
    data_pagamento  = db.Column(db.Date)
    status          = db.Column(db.String(20), default='EMITIDA')  # EMITIDA | ENVIADA | PAGO | CANCELADA
    mes_ref         = db.Column(db.String(20), default='')
    observacao      = db.Column(db.String(300), default='')
    # Pipeline de execução da NF
    relatorio_recebido  = db.Column(db.Boolean, default=False)   # 1. Relatório recebido do cliente
    empenho             = db.Column(db.String(80), default='')   # 2. Empenho / Nº NF do cliente
    exige_certidoes     = db.Column(db.Boolean, default=False)   # flag: cliente exige certidões
    nf_pedida_contador  = db.Column(db.Boolean, default=False)   # 3. NF pedida ao contador
    contador_enviou_nf  = db.Column(db.Boolean, default=False)   # 4. Contador enviou a NF
    nf_enviada_tomador  = db.Column(db.Boolean, default=False)   # 5. NF enviada ao tomador

    @property
    def imposto_valor(self):
        return round(self.valor * self.imposto_pct / 100, 2)

    @property
    def valor_liquido(self):
        return round(self.valor - self.imposto_valor, 2)

    @property
    def pipeline_steps(self):
        """Retorna lista de (campo, label, valor) para exibição."""
        return [
            ('relatorio_recebido', 'Relatório recebido',    self.relatorio_recebido),
            ('nf_pedida_contador', 'NF pedida ao contador', self.nf_pedida_contador),
            ('contador_enviou_nf', 'Contador enviou NF',    self.contador_enviou_nf),
            ('nf_enviada_tomador', 'NF enviada ao tomador', self.nf_enviada_tomador),
        ]

    @property
    def pipeline_concluido(self):
        return sum(1 for _, _, v in self.pipeline_steps if v)

    @property
    def pipeline_total(self):
        return len(self.pipeline_steps)


class Evento(db.Model):
    __tablename__ = 'eventos'
    id               = db.Column(db.Integer, primary_key=True)
    data             = db.Column(db.Date, nullable=False)
    cliente_id       = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    cliente          = db.relationship('Cliente', backref='eventos')
    interprete_id    = db.Column(db.Integer, db.ForeignKey('interpretes.id'), nullable=True)
    interprete       = db.relationship('Interprete', backref='eventos')
    descricao        = db.Column(db.String(200), default='')
    horas            = db.Column(db.Float, default=0)
    valor_cobrado    = db.Column(db.Float, default=0)    # valor da NF / cobrado do cliente
    valor_interprete = db.Column(db.Float, default=0)    # combinado com intérprete
    nf_id              = db.Column(db.Integer, db.ForeignKey('notas_fiscais.id'), nullable=True)
    nf                 = db.relationship('NotaFiscal', backref='eventos')
    mes_ref            = db.Column(db.String(20), default='')
    # Confirmação do intérprete
    status_interprete  = db.Column(db.String(20), default='NAO_ENVIADO')  # NAO_ENVIADO | AGUARDANDO | ACEITO | RECUSADO
    token_confirmacao  = db.Column(db.String(64),  default='')
    data_confirmacao   = db.Column(db.DateTime)

    @property
    def imposto_valor(self):
        return round(self.valor_cobrado * 11.5 / 100, 2)

    @property
    def lucro_evento(self):
        return round(self.valor_cobrado - self.imposto_valor - self.valor_interprete, 2)


class DespesaFixa(db.Model):
    __tablename__ = 'despesas_fixas'
    id              = db.Column(db.Integer, primary_key=True)
    nome            = db.Column(db.String(120), nullable=False)
    valor           = db.Column(db.Float, nullable=False)
    categoria       = db.Column(db.String(80), default='')
    mes_ref         = db.Column(db.String(20), default='')
    data_vencimento = db.Column(db.Date)
    pago            = db.Column(db.Boolean, default=False)
    data_pgto       = db.Column(db.Date)


class Boleto(db.Model):
    __tablename__ = 'boletos'
    id              = db.Column(db.Integer, primary_key=True)
    beneficiario    = db.Column(db.String(200), default='')   # quem emitiu
    valor           = db.Column(db.Float,  default=0)
    data_vencimento = db.Column(db.Date)
    data_importacao = db.Column(db.DateTime, default=datetime.utcnow)
    codigo_barras   = db.Column(db.String(200), default='')
    status          = db.Column(db.String(20),  default='PENDENTE')  # PENDENTE | PAGO | VENCIDO
    data_pgto       = db.Column(db.Date)
    origem          = db.Column(db.String(20),  default='manual')    # manual | gmail | inter
    email_msg_id    = db.Column(db.String(200), default='')          # evita duplicata
    inter_tx_id     = db.Column(db.String(100), default='')          # id Inter API
    pdf_path        = db.Column(db.String(300), default='')
    observacao      = db.Column(db.String(300), default='')

    @property
    def vencido(self):
        return (self.data_vencimento and
                self.data_vencimento < datetime.now().date() and
                self.status == 'PENDENTE')

    @property
    def dias_vencimento(self):
        if not self.data_vencimento:
            return None
        return (self.data_vencimento - datetime.now().date()).days

    @property
    def status_real(self):
        if self.status == 'PAGO':
            return 'PAGO'
        if self.vencido:
            return 'VENCIDO'
        return 'PENDENTE'


class ConfigSistema(db.Model):
    """Configurações gerais: SMTP, nome empresa, etc."""
    __tablename__ = 'config_sistema'
    id    = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(80), unique=True, nullable=False)
    valor = db.Column(db.String(500), default='')

    @staticmethod
    def get(chave, default=''):
        c = ConfigSistema.query.filter_by(chave=chave).first()
        return c.valor if c else default

    @staticmethod
    def set(chave, valor):
        c = ConfigSistema.query.filter_by(chave=chave).first()
        if c:
            c.valor = valor
        else:
            db.session.add(ConfigSistema(chave=chave, valor=valor))
        db.session.commit()


class PagamentoInterprete(db.Model):
    __tablename__ = 'pagamentos_interpretes'
    id             = db.Column(db.Integer, primary_key=True)
    interprete_id  = db.Column(db.Integer, db.ForeignKey('interpretes.id'), nullable=True)
    interprete_rel = db.relationship('Interprete', backref='pagamentos')
    interprete_nome= db.Column(db.String(120), default='')
    contrato       = db.Column(db.String(80),  default='')
    modalidade     = db.Column(db.String(80),  default='')
    valor_hora     = db.Column(db.Float, default=0)
    horas          = db.Column(db.Float, default=0)
    total          = db.Column(db.Float, default=0)
    status         = db.Column(db.String(20), default='PENDENTE')
    data_pgto      = db.Column(db.Date)
    mes_ref        = db.Column(db.String(20), default='')


# ══════════════════════════════════════════════════════════
#  HELPERS
# ══════════════════════════════════════════════════════════

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(Usuario, int(user_id))


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.nivel != 'admin':
            flash('Acesso restrito a administradores.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated


def parse_valor(s):
    try:
        return float(str(s).replace('R$', '').replace('.', '').replace(',', '.').strip())
    except Exception:
        return 0.0


def fmt_brl(value):
    if value is None:
        return 'R$ 0,00'
    return 'R$ {:,.2f}'.format(value).replace(',', 'X').replace('.', ',').replace('X', '.')


app.jinja_env.filters['brl'] = fmt_brl


@app.context_processor
def inject_globals():
    return {'now': datetime.now()}


# ══════════════════════════════════════════════════════════
#  EMAIL HELPER
# ══════════════════════════════════════════════════════════

def _html_convite(ev, url_aceitar, url_recusar):
    cliente  = ev.cliente.nome  if ev.cliente    else '—'
    interp   = ev.interprete.nome if ev.interprete else '—'
    data_fmt = ev.data.strftime('%d/%m/%Y')
    valor    = fmt_brl(ev.valor_interprete)
    desc     = ev.descricao or '—'
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="UTF-8">
<style>
  body{{margin:0;padding:20px;background:#0f172a;font-family:Arial,sans-serif}}
  .card{{max-width:520px;margin:0 auto;background:#1e293b;border-radius:16px;overflow:hidden}}
  .hdr{{background:#6c63ff;padding:24px;text-align:center;color:#fff}}
  .hdr h1{{margin:0;font-size:22px}}
  .hdr p{{margin:6px 0 0;opacity:.8;font-size:13px}}
  .body{{padding:28px}}
  .greeting{{color:#94a3b8;font-size:14px;margin:0 0 20px}}
  .greeting strong{{color:#e2e8f0}}
  .table{{width:100%;border-collapse:collapse;margin-bottom:24px}}
  .table td{{padding:10px 12px;font-size:14px;border-bottom:1px solid #334155}}
  .table td:first-child{{color:#94a3b8;width:40%}}
  .table td:last-child{{color:#e2e8f0;font-weight:600}}
  .table tr:last-child td{{border-bottom:none}}
  .valor-td{{color:#22c55e !important;font-size:16px}}
  .btns{{display:flex;gap:12px}}
  .btn{{flex:1;padding:14px;text-align:center;text-decoration:none;border-radius:10px;font-weight:700;font-size:15px;display:block}}
  .aceitar{{background:#22c55e;color:#fff}}
  .recusar{{background:#ef4444;color:#fff}}
  .footer{{background:#0f172a;padding:14px;text-align:center;font-size:11px;color:#475569}}
</style></head><body>
<div class="card">
  <div class="hdr"><h1>SISTEMA CONTROLE FINANCEIRO</h1><p>Convite de Evento</p></div>
  <div class="body">
    <p class="greeting">Olá <strong>{interp}</strong>, você recebeu um convite para o seguinte evento:</p>
    <table class="table">
      <tr><td>Data</td><td>{data_fmt}</td></tr>
      <tr><td>Local / Tomador</td><td>{cliente}</td></tr>
      <tr><td>Descrição</td><td>{desc}</td></tr>
      <tr><td>Horas</td><td>{ev.horas}h</td></tr>
      <tr><td>Seu valor (R$)</td><td class="valor-td">{valor}</td></tr>
    </table>
    <p style="color:#94a3b8;font-size:13px;margin-bottom:16px">Por favor confirme sua disponibilidade:</p>
    <div class="btns">
      <a href="{url_aceitar}" class="btn aceitar">✓&nbsp; ACEITAR</a>
      <a href="{url_recusar}" class="btn recusar">✗&nbsp; RECUSAR</a>
    </div>
  </div>
  <div class="footer">SISTEMA CONTROLE FINANCEIRO &nbsp;·&nbsp; Este link expira em 7 dias</div>
</div></body></html>"""


def enviar_email_smtp(destinatario, assunto, html_body):
    """Envia email via SMTP configurado no sistema. Retorna (ok: bool, msg: str)."""
    smtp_host  = ConfigSistema.get('smtp_host',  'smtp.gmail.com')
    smtp_port  = int(ConfigSistema.get('smtp_port', '587'))
    smtp_user  = ConfigSistema.get('smtp_user',  '')
    smtp_pass  = ConfigSistema.get('smtp_pass',  '')
    remetente  = ConfigSistema.get('smtp_from',  smtp_user)

    if not smtp_user or not smtp_pass:
        return False, 'Email nao configurado. Va em Configuracoes > Email.'

    msg = MIMEMultipart('alternative')
    msg['Subject'] = assunto
    msg['From']    = f'SISTEMA CONTROLE FINANCEIRO <{remetente}>'
    msg['To']      = destinatario
    msg.attach(MIMEText(html_body, 'html', 'utf-8'))

    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.login(smtp_user, smtp_pass)
            server.sendmail(remetente, destinatario, msg.as_string())
        return True, 'Email enviado com sucesso!'
    except Exception as e:
        return False, f'Erro ao enviar email: {str(e)}'


# ══════════════════════════════════════════════════════════
#  AUTH
# ══════════════════════════════════════════════════════════

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        senha    = request.form.get('senha', '')
        user     = Usuario.query.filter_by(username=username, ativo=True).first()
        if user and user.check_senha(senha):
            login_user(user, remember=True)
            return redirect(request.args.get('next') or url_for('dashboard'))
        flash('Usuário ou senha incorretos.', 'danger')
    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


# ══════════════════════════════════════════════════════════
#  DASHBOARD
# ══════════════════════════════════════════════════════════

@app.route('/')
@login_required
def dashboard():
    mes_atual = datetime.now().strftime('%B/%Y').capitalize()

    nfs_pagas     = NotaFiscal.query.filter_by(status='PAGO').all()
    nfs_pendentes = NotaFiscal.query.filter(NotaFiscal.status.in_(['EMITIDA', 'ENVIADA'])).all()
    total_recebido  = sum(n.valor for n in nfs_pagas)
    total_pendente  = sum(n.valor for n in nfs_pendentes)

    nfs_mes         = NotaFiscal.query.filter_by(mes_ref=mes_atual, status='PAGO').all()
    receita_mes     = sum(n.valor for n in nfs_mes)
    imposto_mes     = sum(n.imposto_valor for n in nfs_mes)
    liquido_mes     = receita_mes - imposto_mes

    pgtos_pend      = PagamentoInterprete.query.filter_by(status='PENDENTE').all()
    total_int_pend  = sum(p.total for p in pgtos_pend)

    despesas_mes    = DespesaFixa.query.filter_by(mes_ref=mes_atual).all()
    total_desp_mes  = sum(d.valor for d in despesas_mes)

    ultimas_nfs     = NotaFiscal.query.order_by(NotaFiscal.id.desc()).limit(6).all()

    # Últimos eventos
    ultimos_eventos = Evento.query.order_by(Evento.data.desc()).limit(5).all()

    return render_template('dashboard.html',
        mes_atual=mes_atual,
        total_recebido=total_recebido,
        total_pendente=total_pendente,
        receita_mes=receita_mes,
        imposto_mes=imposto_mes,
        liquido_mes=liquido_mes,
        total_int_pend=total_int_pend,
        total_desp_mes=total_desp_mes,
        ultimas_nfs=ultimas_nfs,
        ultimos_eventos=ultimos_eventos,
        nfs_pendentes_count=len(nfs_pendentes),
    )


# ══════════════════════════════════════════════════════════
#  NOTAS FISCAIS
# ══════════════════════════════════════════════════════════

@app.route('/notas')
@login_required
def notas():
    mes    = request.args.get('mes', '')
    status = request.args.get('status', '')
    q = NotaFiscal.query
    if mes:    q = q.filter_by(mes_ref=mes)
    if status: q = q.filter_by(status=status)
    lista  = q.order_by(NotaFiscal.numero.desc()).all()
    clientes = Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all()
    meses  = [m[0] for m in db.session.query(NotaFiscal.mes_ref).distinct().all() if m[0]]
    total_bruto   = sum(n.valor for n in lista)
    total_imposto = sum(n.imposto_valor for n in lista)
    total_liquido = total_bruto - total_imposto
    return render_template('notas.html', notas=lista, clientes=clientes, meses=meses,
                           total_bruto=total_bruto, total_imposto=total_imposto,
                           total_liquido=total_liquido, mes_sel=mes, status_sel=status)


@app.route('/notas/nova', methods=['GET', 'POST'])
@login_required
def nova_nota():
    if request.method == 'POST':
        nf = NotaFiscal(
            numero      = request.form['numero'].strip(),
            cliente_id  = request.form.get('cliente_id') or None,
            valor       = parse_valor(request.form.get('valor', '0')),
            imposto_pct = parse_valor(request.form.get('imposto_pct', '11.5')),
            status      = request.form.get('status', 'EMITIDA'),
            mes_ref     = request.form.get('mes_ref', '').strip(),
            observacao  = request.form.get('observacao', '').strip(),
            empenho     = request.form.get('empenho', '').strip(),
            exige_certidoes    = bool(request.form.get('exige_certidoes')),
            relatorio_recebido = bool(request.form.get('relatorio_recebido')),
            nf_pedida_contador = bool(request.form.get('nf_pedida_contador')),
            contador_enviou_nf = bool(request.form.get('contador_enviou_nf')),
            nf_enviada_tomador = bool(request.form.get('nf_enviada_tomador')),
        )
        for campo, attr in [('data_emissao','data_emissao'),
                            ('data_envio','data_envio'),
                            ('data_pagamento','data_pagamento')]:
            val = request.form.get(campo)
            if val:
                setattr(nf, attr, datetime.strptime(val, '%Y-%m-%d').date())
        db.session.add(nf)
        db.session.commit()
        flash(f'NF {nf.numero} cadastrada com sucesso!', 'success')
        return redirect(url_for('notas'))
    clientes = Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all()
    return render_template('nova_nota.html', clientes=clientes)


@app.route('/notas/<int:nf_id>/editar', methods=['GET', 'POST'])
@login_required
def editar_nota(nf_id):
    nf = db.session.get(NotaFiscal, nf_id) or (None, abort(404))[0]
    if request.method == 'POST':
        nf.valor       = parse_valor(request.form.get('valor', '0'))
        nf.imposto_pct = parse_valor(request.form.get('imposto_pct', '11.5'))
        nf.status      = request.form['status']
        nf.mes_ref     = request.form.get('mes_ref', '').strip()
        nf.observacao  = request.form.get('observacao', '').strip()
        nf.cliente_id  = request.form.get('cliente_id') or None
        nf.empenho             = request.form.get('empenho', '').strip()
        nf.exige_certidoes     = bool(request.form.get('exige_certidoes'))
        nf.relatorio_recebido  = bool(request.form.get('relatorio_recebido'))
        nf_pedida_contador_val = bool(request.form.get('nf_pedida_contador'))
        nf.nf_pedida_contador  = nf_pedida_contador_val
        nf.contador_enviou_nf  = bool(request.form.get('contador_enviou_nf'))
        nf.nf_enviada_tomador  = bool(request.form.get('nf_enviada_tomador'))
        for campo, attr in [('data_emissao','data_emissao'),
                            ('data_envio','data_envio'),
                            ('data_pagamento','data_pagamento')]:
            val = request.form.get(campo)
            setattr(nf, attr, datetime.strptime(val, '%Y-%m-%d').date() if val else None)
        db.session.commit()
        flash('Nota Fiscal atualizada!', 'success')
        return redirect(url_for('notas'))
    clientes = Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all()
    return render_template('editar_nota.html', nf=nf, clientes=clientes)


@app.route('/notas/<int:nf_id>/toggle/<campo>', methods=['POST'])
@login_required
def toggle_nf_campo(nf_id, campo):
    """Alterna um campo booleano da NF via AJAX."""
    PERMITIDOS = ['relatorio_recebido', 'exige_certidoes',
                  'nf_pedida_contador', 'contador_enviou_nf', 'nf_enviada_tomador']
    nf = db.session.get(NotaFiscal, nf_id)
    if not nf or campo not in PERMITIDOS:
        return {'ok': False}, 400
    setattr(nf, campo, not getattr(nf, campo))
    db.session.commit()
    return {'ok': True, 'value': bool(getattr(nf, campo))}


@app.route('/notas/<int:nf_id>/empenho', methods=['POST'])
@login_required
def salvar_empenho(nf_id):
    """Salva o número de empenho via AJAX."""
    nf = db.session.get(NotaFiscal, nf_id)
    if not nf:
        return {'ok': False}, 404
    nf.empenho = request.json.get('empenho', '').strip()
    db.session.commit()
    return {'ok': True, 'empenho': nf.empenho}


@app.route('/notas/<int:nf_id>/excluir', methods=['POST'])
@login_required
@admin_required
def excluir_nota(nf_id):
    nf = db.session.get(NotaFiscal, nf_id)
    if nf:
        db.session.delete(nf)
        db.session.commit()
        flash(f'NF {nf.numero} removida.', 'success')
    return redirect(url_for('notas'))


# ══════════════════════════════════════════════════════════
#  EVENTOS / ORDENS DE SERVIÇO
# ══════════════════════════════════════════════════════════

@app.route('/eventos')
@login_required
def eventos():
    mes   = request.args.get('mes', '')
    q     = Evento.query
    if mes: q = q.filter_by(mes_ref=mes)
    lista = q.order_by(Evento.data.desc()).all()
    meses = [m[0] for m in db.session.query(Evento.mes_ref).distinct().all() if m[0]]
    total_cobrado    = sum(e.valor_cobrado for e in lista)
    total_imposto    = sum(e.imposto_valor for e in lista)
    total_interpretes= sum(e.valor_interprete for e in lista)
    total_lucro      = sum(e.lucro_evento for e in lista)
    return render_template('eventos.html', eventos=lista, meses=meses, mes_sel=mes,
                           total_cobrado=total_cobrado, total_imposto=total_imposto,
                           total_interpretes=total_interpretes, total_lucro=total_lucro)


@app.route('/eventos/novo', methods=['GET', 'POST'])
@login_required
def novo_evento():
    if request.method == 'POST':
        ev = Evento(
            data             = datetime.strptime(request.form['data'], '%Y-%m-%d').date(),
            cliente_id       = request.form.get('cliente_id') or None,
            interprete_id    = request.form.get('interprete_id') or None,
            descricao        = request.form.get('descricao', '').strip(),
            horas            = parse_valor(request.form.get('horas', '0')),
            valor_cobrado    = parse_valor(request.form.get('valor_cobrado', '0')),
            valor_interprete = parse_valor(request.form.get('valor_interprete', '0')),
            nf_id            = request.form.get('nf_id') or None,
            mes_ref          = request.form.get('mes_ref', '').strip(),
        )
        db.session.add(ev)
        db.session.commit()
        flash('Evento cadastrado com sucesso!', 'success')
        return redirect(url_for('eventos'))
    clientes    = Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all()
    interpretes = Interprete.query.filter_by(ativo=True).order_by(Interprete.nome).all()
    notas_lista = NotaFiscal.query.order_by(NotaFiscal.numero.desc()).all()
    return render_template('novo_evento.html', clientes=clientes,
                           interpretes=interpretes, notas=notas_lista)


@app.route('/eventos/<int:ev_id>/enviar-convite', methods=['POST'])
@login_required
def enviar_convite(ev_id):
    ev = db.session.get(Evento, ev_id)
    if not ev:
        flash('Evento não encontrado.', 'danger')
        return redirect(url_for('eventos'))

    if not ev.interprete:
        flash('Evento sem intérprete vinculado.', 'danger')
        return redirect(url_for('eventos'))

    if not ev.interprete.email:
        flash(f'Intérprete {ev.interprete.nome} não tem email cadastrado.', 'danger')
        return redirect(url_for('eventos'))

    # Gera token único
    token = secrets.token_urlsafe(32)
    ev.token_confirmacao = token
    ev.status_interprete = 'AGUARDANDO'
    db.session.commit()

    url_base    = request.host_url.rstrip('/')
    url_aceitar = f'{url_base}/confirmar/{token}/aceito'
    url_recusar = f'{url_base}/confirmar/{token}/recusado'

    html = _html_convite(ev, url_aceitar, url_recusar)
    cliente_nome = ev.cliente.nome if ev.cliente else 'evento'
    assunto = f'SISTEMA CONTROLE FINANCEIRO — Convite: {cliente_nome} em {ev.data.strftime("%d/%m/%Y")}'

    ok, msg = enviar_email_smtp(ev.interprete.email, assunto, html)
    flash(msg, 'success' if ok else 'danger')
    if not ok:
        ev.status_interprete = 'NAO_ENVIADO'
        db.session.commit()
    return redirect(url_for('eventos'))


@app.route('/confirmar/<token>/<acao>')
def confirmar_evento(token, acao):
    """Rota pública — intérprete clica no link do email."""
    ev = Evento.query.filter_by(token_confirmacao=token).first()
    if not ev or not token:
        return render_template('confirmar_evento.html', status='invalido')

    if acao == 'aceito':
        ev.status_interprete = 'ACEITO'
    elif acao == 'recusado':
        ev.status_interprete = 'RECUSADO'
    else:
        return render_template('confirmar_evento.html', status='invalido')

    ev.data_confirmacao = datetime.now()
    db.session.commit()
    return render_template('confirmar_evento.html', ev=ev, status=acao)


@app.route('/eventos/<int:ev_id>/excluir', methods=['POST'])
@login_required
@admin_required
def excluir_evento(ev_id):
    ev = db.session.get(Evento, ev_id)
    if ev:
        db.session.delete(ev)
        db.session.commit()
        flash('Evento removido.', 'success')
    return redirect(url_for('eventos'))


# ══════════════════════════════════════════════════════════
#  CLIENTES
# ══════════════════════════════════════════════════════════

@app.route('/clientes')
@login_required
def clientes():
    lista = Cliente.query.order_by(Cliente.nome).all()
    return render_template('clientes.html', clientes=lista)


@app.route('/clientes/novo', methods=['GET', 'POST'])
@login_required
def novo_cliente():
    if request.method == 'POST':
        c = Cliente(
            nome            = request.form['nome'].strip(),
            cnpj            = request.form.get('cnpj', '').strip(),
            cidade          = request.form.get('cidade', '').strip(),
            estado          = request.form.get('estado', '').strip().upper(),
            iss_aliquota    = parse_valor(request.form.get('iss_aliquota', '2.0')),
            exige_certidoes = bool(request.form.get('exige_certidoes')),
        )
        db.session.add(c)
        db.session.commit()
        flash(f'Cliente {c.nome} cadastrado!', 'success')
        return redirect(url_for('clientes'))
    return render_template('novo_cliente.html')


@app.route('/clientes/<int:c_id>/editar', methods=['GET', 'POST'])
@login_required
def editar_cliente(c_id):
    c = db.session.get(Cliente, c_id)
    if request.method == 'POST':
        c.nome            = request.form['nome'].strip()
        c.cnpj            = request.form.get('cnpj', '').strip()
        c.cidade          = request.form.get('cidade', '').strip()
        c.estado          = request.form.get('estado', '').strip().upper()
        c.iss_aliquota    = parse_valor(request.form.get('iss_aliquota', '2.0'))
        c.exige_certidoes = bool(request.form.get('exige_certidoes'))
        db.session.commit()
        flash('Cliente atualizado!', 'success')
        return redirect(url_for('clientes'))
    return render_template('editar_cliente.html', cliente=c)


# ══════════════════════════════════════════════════════════
#  INTÉRPRETES
# ══════════════════════════════════════════════════════════

@app.route('/interpretes')
@login_required
def interpretes():
    lista = Interprete.query.order_by(Interprete.nome).all()
    return render_template('interpretes.html', interpretes=lista)


@app.route('/interpretes/novo', methods=['GET', 'POST'])
@login_required
def novo_interprete():
    if request.method == 'POST':
        i = Interprete(
            nome  = request.form['nome'].strip(),
            email = request.form.get('email', '').strip(),
            pix   = request.form.get('pix', '').strip(),
            banco = request.form.get('banco', '').strip(),
        )
        db.session.add(i)
        db.session.commit()
        flash(f'Intérprete {i.nome} cadastrado!', 'success')
        return redirect(url_for('interpretes'))
    return render_template('novo_interprete.html')


@app.route('/interpretes/<int:i_id>/editar', methods=['GET', 'POST'])
@login_required
def editar_interprete(i_id):
    i = db.session.get(Interprete, i_id)
    if request.method == 'POST':
        i.nome  = request.form['nome'].strip()
        i.email = request.form.get('email', '').strip()
        i.pix   = request.form.get('pix', '').strip()
        i.banco = request.form.get('banco', '').strip()
        db.session.commit()
        flash('Intérprete atualizado!', 'success')
        return redirect(url_for('interpretes'))
    return render_template('editar_interprete.html', interprete=i)


# ══════════════════════════════════════════════════════════
#  DESPESAS
# ══════════════════════════════════════════════════════════

@app.route('/despesas')
@login_required
def despesas():
    mes   = request.args.get('mes', '')
    q     = DespesaFixa.query
    if mes: q = q.filter_by(mes_ref=mes)
    lista = q.order_by(DespesaFixa.data_vencimento).all()
    meses = [m[0] for m in db.session.query(DespesaFixa.mes_ref).distinct().all() if m[0]]
    total      = sum(d.valor for d in lista)
    total_pago = sum(d.valor for d in lista if d.pago)
    total_pend = total - total_pago
    return render_template('despesas.html', despesas=lista, meses=meses, mes_sel=mes,
                           total=total, total_pago=total_pago, total_pend=total_pend)


@app.route('/despesas/nova', methods=['GET', 'POST'])
@login_required
def nova_despesa():
    if request.method == 'POST':
        d = DespesaFixa(
            nome      = request.form['nome'].strip(),
            valor     = parse_valor(request.form.get('valor', '0')),
            categoria = request.form.get('categoria', '').strip(),
            mes_ref   = request.form.get('mes_ref', '').strip(),
            pago      = bool(request.form.get('pago')),
        )
        if request.form.get('data_vencimento'):
            d.data_vencimento = datetime.strptime(request.form['data_vencimento'], '%Y-%m-%d').date()
        if request.form.get('data_pgto'):
            d.data_pgto = datetime.strptime(request.form['data_pgto'], '%Y-%m-%d').date()
        db.session.add(d)
        db.session.commit()
        flash('Despesa cadastrada!', 'success')
        return redirect(url_for('despesas'))
    return render_template('nova_despesa.html')


@app.route('/despesas/<int:d_id>/pagar', methods=['POST'])
@login_required
def pagar_despesa(d_id):
    d = db.session.get(DespesaFixa, d_id)
    if d:
        d.pago     = True
        d.data_pgto = datetime.now().date()
        db.session.commit()
        flash(f'"{d.nome}" marcada como paga!', 'success')
    return redirect(url_for('despesas'))


@app.route('/despesas/<int:d_id>/excluir', methods=['POST'])
@login_required
@admin_required
def excluir_despesa(d_id):
    d = db.session.get(DespesaFixa, d_id)
    if d:
        db.session.delete(d)
        db.session.commit()
        flash('Despesa removida.', 'success')
    return redirect(url_for('despesas'))


# ══════════════════════════════════════════════════════════
#  DRE / FECHAMENTO MENSAL
# ══════════════════════════════════════════════════════════

@app.route('/dre')
@login_required
def dre():
    mes_default = datetime.now().strftime('%B/%Y').capitalize()
    mes = request.args.get('mes', mes_default)

    # Receitas (NFs pagas no mês)
    nfs_mes       = NotaFiscal.query.filter_by(mes_ref=mes, status='PAGO').all()
    receita_bruta = sum(n.valor for n in nfs_mes)
    total_imposto = sum(n.imposto_valor for n in nfs_mes)
    receita_liq   = receita_bruta - total_imposto

    # Intérpretes pagos no mês
    pgtos_mes         = PagamentoInterprete.query.filter_by(mes_ref=mes).all()
    total_interpretes = sum(p.total for p in pgtos_mes)

    # Margem operacional
    margem = receita_liq - total_interpretes

    # Despesas fixas
    despesas_mes  = DespesaFixa.query.filter_by(mes_ref=mes).all()
    total_despesas= sum(d.valor for d in despesas_mes)

    # Lucro líquido
    lucro_liquido = margem - total_despesas

    # NFs pendentes do mês (contexto)
    nfs_pend_mes = NotaFiscal.query.filter(
        NotaFiscal.mes_ref == mes,
        NotaFiscal.status.in_(['EMITIDA', 'ENVIADA'])
    ).all()
    pendente_mes = sum(n.valor for n in nfs_pend_mes)

    meses = sorted(set(
        [m[0] for m in db.session.query(NotaFiscal.mes_ref).distinct().all() if m[0]] +
        [m[0] for m in db.session.query(DespesaFixa.mes_ref).distinct().all() if m[0]]
    ))

    return render_template('dre.html',
        mes=mes, meses=meses,
        nfs_mes=nfs_mes,
        receita_bruta=receita_bruta,
        total_imposto=total_imposto,
        receita_liq=receita_liq,
        pgtos_mes=pgtos_mes,
        total_interpretes=total_interpretes,
        margem=margem,
        despesas_mes=despesas_mes,
        total_despesas=total_despesas,
        lucro_liquido=lucro_liquido,
        nfs_pend_mes=nfs_pend_mes,
        pendente_mes=pendente_mes,
    )


# ══════════════════════════════════════════════════════════
#  USUÁRIOS
# ══════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════
#  BOLETOS
# ══════════════════════════════════════════════════════════

@app.route('/boletos')
@login_required
def boletos():
    status = request.args.get('status', '')
    origem = request.args.get('origem', '')
    q = Boleto.query
    if status == 'VENCIDO':
        from datetime import date
        q = q.filter(Boleto.data_vencimento < date.today(), Boleto.status == 'PENDENTE')
    elif status:
        q = q.filter_by(status=status)
    if origem:
        q = q.filter_by(origem=origem)
    lista = q.order_by(Boleto.data_vencimento.asc().nullslast()).all()

    total_pendente = sum(b.valor for b in lista if b.status_real in ('PENDENTE','VENCIDO'))
    total_vencido  = sum(b.valor for b in lista if b.status_real == 'VENCIDO')
    total_pago     = sum(b.valor for b in Boleto.query.filter_by(status='PAGO').all())
    count_vencido  = sum(1 for b in Boleto.query.all() if b.status_real == 'VENCIDO')

    return render_template('boletos.html',
        boletos=lista, status_sel=status, origem_sel=origem,
        total_pendente=total_pendente, total_vencido=total_vencido,
        total_pago=total_pago, count_vencido=count_vencido)


@app.route('/boletos/buscar-gmail', methods=['POST'])
@login_required
def boletos_buscar_gmail():
    dias = int(request.form.get('dias', 90))
    try:
        novos, erros = buscar_boletos_gmail(dias)
        msg = f'{novos} boleto(s) importado(s) do Gmail.'
        if erros:
            msg += f' ({len(erros)} erro(s) ignorados)'
        flash(msg, 'success' if novos >= 0 else 'warning')
    except Exception as e:
        flash(f'Erro ao conectar ao Gmail: {e}', 'danger')
    return redirect(url_for('boletos'))


@app.route('/boletos/buscar-inter', methods=['POST'])
@login_required
def boletos_buscar_inter():
    dias = int(request.form.get('dias', 60))
    novos, erros = buscar_boletos_inter(dias)
    msg = f'{novos} boleto(s) importado(s) do Banco Inter.'
    if erros:
        msg += ' Erro: ' + erros[0]
    flash(msg, 'success' if not erros else 'warning')
    return redirect(url_for('boletos'))


@app.route('/boletos/novo', methods=['GET', 'POST'])
@login_required
def novo_boleto():
    if request.method == 'POST':
        venc_str = request.form.get('data_vencimento')
        b = Boleto(
            beneficiario  = request.form.get('beneficiario', '').strip(),
            valor         = parse_valor(request.form.get('valor', '0')),
            data_vencimento = datetime.strptime(venc_str, '%Y-%m-%d').date() if venc_str else None,
            codigo_barras = request.form.get('codigo_barras', '').strip(),
            observacao    = request.form.get('observacao', '').strip(),
            origem        = 'manual',
        )
        # PDF upload
        f = request.files.get('pdf_file')
        if f and f.filename.lower().endswith('.pdf'):
            nome = f'manual_{secrets.token_hex(8)}.pdf'
            caminho = BOLETOS_PDF_DIR / nome
            f.save(caminho)
            b.pdf_path = str(caminho)
            if not b.valor or not b.data_vencimento:
                txt = _extrair_texto_pdf(caminho)
                info = _extrair_info_texto(txt)
                if not b.valor:           b.valor = info.get('valor', 0)
                if not b.data_vencimento: b.data_vencimento = info.get('data_vencimento')
                if not b.beneficiario:    b.beneficiario = info.get('beneficiario', '')
                if not b.codigo_barras:   b.codigo_barras = info.get('codigo_barras', '')
        db.session.add(b)
        db.session.commit()
        flash('Boleto cadastrado!', 'success')
        return redirect(url_for('boletos'))
    return render_template('novo_boleto.html')


@app.route('/boletos/<int:b_id>/pagar', methods=['POST'])
@login_required
def pagar_boleto(b_id):
    b = db.session.get(Boleto, b_id)
    if b:
        b.status   = 'PAGO'
        b.data_pgto = datetime.now().date()
        db.session.commit()
        flash(f'Boleto "{b.beneficiario}" marcado como pago!', 'success')
    return redirect(url_for('boletos'))


@app.route('/boletos/<int:b_id>/excluir', methods=['POST'])
@login_required
@admin_required
def excluir_boleto(b_id):
    b = db.session.get(Boleto, b_id)
    if b:
        if b.pdf_path and os.path.exists(b.pdf_path):
            os.remove(b.pdf_path)
        db.session.delete(b)
        db.session.commit()
        flash('Boleto removido.', 'success')
    return redirect(url_for('boletos'))


@app.route('/boletos/<int:b_id>/pdf')
@login_required
def download_boleto_pdf(b_id):
    from flask import send_file
    b = db.session.get(Boleto, b_id)
    if b and b.pdf_path and os.path.exists(b.pdf_path):
        return send_file(b.pdf_path, as_attachment=True,
                         download_name=f'boleto_{b.beneficiario[:20]}_{b_id}.pdf')
    flash('PDF não disponível.', 'warning')
    return redirect(url_for('boletos'))


@app.route('/config-inter', methods=['GET', 'POST'])
@login_required
@admin_required
def config_inter():
    if request.method == 'POST':
        ConfigSistema.set('inter_client_id',     request.form.get('inter_client_id', '').strip())
        ConfigSistema.set('inter_client_secret', request.form.get('inter_client_secret', '').strip())
        ConfigSistema.set('inter_cert_path',     request.form.get('inter_cert_path', '').strip())
        ConfigSistema.set('inter_key_path',      request.form.get('inter_key_path', '').strip())
        flash('Configurações do Banco Inter salvas!', 'success')
        return redirect(url_for('config_inter'))
    inter_client_id     = ConfigSistema.get('inter_client_id')
    inter_client_secret = ConfigSistema.get('inter_client_secret')
    inter_cert_path     = ConfigSistema.get('inter_cert_path')
    inter_key_path      = ConfigSistema.get('inter_key_path')
    inter_ok = bool(inter_client_id and inter_client_secret and inter_cert_path and inter_key_path)
    return render_template('config_inter.html',
        inter_client_id=inter_client_id,
        inter_client_secret=inter_client_secret,
        inter_cert_path=inter_cert_path,
        inter_key_path=inter_key_path,
        inter_ok=inter_ok)


@app.route('/config-email', methods=['GET', 'POST'])
@login_required
@admin_required
def config_email():
    if request.method == 'POST':
        ConfigSistema.set('smtp_host', request.form.get('smtp_host', 'smtp.gmail.com').strip())
        ConfigSistema.set('smtp_port', request.form.get('smtp_port', '587').strip())
        ConfigSistema.set('smtp_user', request.form.get('smtp_user', '').strip())
        ConfigSistema.set('smtp_from', request.form.get('smtp_from', '').strip())
        senha = request.form.get('smtp_pass', '').strip()
        if senha:
            ConfigSistema.set('smtp_pass', senha)
        # Teste de envio
        if request.form.get('testar'):
            ok, msg = enviar_email_smtp(
                ConfigSistema.get('smtp_user'),
                'Teste — SISTEMA CONTROLE FINANCEIRO',
                '<p>Email de teste enviado com sucesso pelo SISTEMA CONTROLE FINANCEIRO!</p>'
            )
            flash(msg, 'success' if ok else 'danger')
        else:
            flash('Configurações salvas!', 'success')
        return redirect(url_for('config_email'))
    cfg = {
        'smtp_host': ConfigSistema.get('smtp_host', 'smtp.gmail.com'),
        'smtp_port': ConfigSistema.get('smtp_port', '587'),
        'smtp_user': ConfigSistema.get('smtp_user', ''),
        'smtp_from': ConfigSistema.get('smtp_from', ''),
        'smtp_pass': ConfigSistema.get('smtp_pass', ''),
    }
    return render_template('config_email.html', cfg=cfg)


@app.route('/usuarios')
@login_required
@admin_required
def usuarios():
    lista = Usuario.query.order_by(Usuario.nome).all()
    return render_template('usuarios.html', usuarios=lista)


@app.route('/usuarios/novo', methods=['GET', 'POST'])
@login_required
@admin_required
def novo_usuario():
    if request.method == 'POST':
        if Usuario.query.filter_by(username=request.form['username']).first():
            flash('Nome de usuário já existe.', 'danger')
            return render_template('novo_usuario.html')
        u = Usuario(
            username = request.form['username'].strip(),
            nome     = request.form['nome'].strip(),
            nivel    = request.form.get('nivel', 'viewer'),
        )
        u.set_senha(request.form['senha'])
        db.session.add(u)
        db.session.commit()
        flash(f'Usuário {u.nome} criado com sucesso!', 'success')
        return redirect(url_for('usuarios'))
    return render_template('novo_usuario.html')


@app.route('/usuarios/<int:u_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_usuario(u_id):
    u = db.session.get(Usuario, u_id)
    if u and u.id != current_user.id:
        u.ativo = not u.ativo
        db.session.commit()
        flash(f'Usuário {u.nome} {"ativado" if u.ativo else "desativado"}.', 'success')
    return redirect(url_for('usuarios'))


# ══════════════════════════════════════════════════════════
#  INIT DATABASE
# ══════════════════════════════════════════════════════════

BOLETOS_PDF_DIR = _DATA / 'boletos_pdf'
BOLETOS_PDF_DIR.mkdir(exist_ok=True)


# ══════════════════════════════════════════════════════════
#  BOLETO PARSING
# ══════════════════════════════════════════════════════════

_RE_BARCODE   = re.compile(
    r'\d{5}\.\d{5}\s+\d{5}\.\d{6}\s+\d{5}\.\d{6}\s+\d\s+\d{14}'   # com pontos
    r'|\d{47}'                                                         # 47 dígitos corridos
    r'|\d{48}',                                                        # concessionária
    re.IGNORECASE)
_RE_VALOR     = re.compile(
    r'(?:valor\s*(?:do\s*document[oe]|cobrado|total|a\s*pagar)?)\s*[:\-]?\s*R?\$?\s*([\d\.]+,\d{2})'
    r'|R\$\s*([\d\.]+,\d{2})',
    re.IGNORECASE)
_RE_VENC      = re.compile(
    r'(?:vencimento|vence|data\s*de\s*vencimento)\s*[:\-]?\s*(\d{2}[\/\-]\d{2}[\/\-]\d{4})',
    re.IGNORECASE)
_RE_BENEF     = re.compile(
    r'(?:benefici[aá]rio|raz[ãa]o\s*social|empresa|cobrador|sacado)\s*[:\-]?\s*([^\n\r<]{3,60})',
    re.IGNORECASE)


def _parse_valor_boleto(s):
    try:
        return float(s.replace('.', '').replace(',', '.'))
    except Exception:
        return 0.0


def _parse_data_br(s):
    for fmt in ('%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except Exception:
            pass
    return None


def _extrair_info_texto(texto):
    """Extrai código de barras, valor, vencimento e beneficiário de um texto."""
    info = {}
    m = _RE_BARCODE.search(texto)
    if m:
        info['codigo_barras'] = re.sub(r'\s+', ' ', m.group()).strip()

    m = _RE_VALOR.search(texto)
    if m:
        raw = m.group(1) or m.group(2)
        info['valor'] = _parse_valor_boleto(raw)

    m = _RE_VENC.search(texto)
    if m:
        d = _parse_data_br(m.group(1))
        if d:
            info['data_vencimento'] = d

    m = _RE_BENEF.search(texto)
    if m:
        info['beneficiario'] = m.group(1).strip()

    return info


def _html_para_texto(html):
    txt = re.sub(r'<[^>]+>', ' ', html)
    return html_lib.unescape(txt)


def _extrair_texto_pdf(caminho):
    if not PDF_OK:
        return ''
    try:
        with pdfplumber.open(caminho) as pdf:
            return '\n'.join(p.extract_text() or '' for p in pdf.pages)
    except Exception:
        return ''


# ══════════════════════════════════════════════════════════
#  GMAIL IMAP — BUSCA DE BOLETOS
# ══════════════════════════════════════════════════════════

_TERMOS_BOLETO = [
    'SUBJECT "boleto"',
    'SUBJECT "fatura"',
    'SUBJECT "cobran"',          # cobrança
    'SUBJECT "vencimento"',
    'SUBJECT "segunda via"',
    'SUBJECT "pagamento"',
    'SUBJECT "NF-e"',
]


def _imap_connect():
    user  = ConfigSistema.get('smtp_user')
    pwd   = ConfigSistema.get('smtp_pass')
    if not user or not pwd:
        raise ValueError('Email não configurado em Config. Email.')
    mail = imaplib.IMAP4_SSL('imap.gmail.com', 993)
    mail.login(user, pwd)
    return mail


def buscar_boletos_gmail(dias=90):
    """Varre Gmail e importa boletos novos. Retorna (novos, erros)."""
    from datetime import date, timedelta
    mail   = _imap_connect()
    mail.select('INBOX')

    existentes = {b.email_msg_id for b in Boleto.query.all() if b.email_msg_id}
    processados = set()
    novos, erros = 0, []

    data_desde = (date.today() - timedelta(days=dias)).strftime('%d-%b-%Y')

    for termo in _TERMOS_BOLETO:
        try:
            _, nums = mail.search(None, termo, f'SINCE "{data_desde}"')
        except Exception:
            continue
        for num in (nums[0].split() if nums and nums[0] else []):
            try:
                _, data = mail.fetch(num, '(RFC822)')
                raw = data[0][1]
                msg = email_lib.message_from_bytes(raw)
                msg_id = msg.get('Message-ID', '') or str(num)

                if msg_id in existentes or msg_id in processados:
                    continue
                processados.add(msg_id)

                assunto  = msg.get('Subject', '')
                remetente= msg.get('From', '')
                corpo_txt = ''
                pdf_salvo = ''

                for part in msg.walk():
                    ct = part.get_content_type()
                    cd = part.get('Content-Disposition', '')

                    if ct == 'text/plain' and 'attachment' not in cd:
                        corpo_txt += part.get_payload(decode=True).decode('utf-8', errors='ignore')
                    elif ct == 'text/html' and 'attachment' not in cd:
                        html_raw = part.get_payload(decode=True).decode('utf-8', errors='ignore')
                        corpo_txt += _html_para_texto(html_raw)
                    elif ct == 'application/pdf' or (cd and '.pdf' in cd.lower()):
                        payload = part.get_payload(decode=True)
                        if payload:
                            nome_pdf = f'gmail_{msg_id.strip("<>").replace("@","_").replace(".","_")[:60]}.pdf'
                            caminho  = BOLETOS_PDF_DIR / nome_pdf
                            with open(caminho, 'wb') as f:
                                f.write(payload)
                            pdf_salvo = str(caminho)
                            corpo_txt += _extrair_texto_pdf(caminho)

                info = _extrair_info_texto(corpo_txt + ' ' + assunto)
                if not info.get('valor') and not info.get('codigo_barras'):
                    continue   # não parece boleto

                b = Boleto(
                    beneficiario  = info.get('beneficiario', remetente[:100]),
                    valor         = info.get('valor', 0),
                    data_vencimento = info.get('data_vencimento'),
                    codigo_barras = info.get('codigo_barras', ''),
                    origem        = 'gmail',
                    email_msg_id  = msg_id,
                    pdf_path      = pdf_salvo,
                    observacao    = f'Assunto: {assunto[:100]}',
                )
                db.session.add(b)
                novos += 1
            except Exception as e:
                erros.append(str(e))

    db.session.commit()
    mail.logout()
    return novos, erros


# ══════════════════════════════════════════════════════════
#  BANCO INTER API — BOLETOS A PAGAR (DDA)
# ══════════════════════════════════════════════════════════

def _inter_token():
    """Obtém access_token OAuth2 do Banco Inter."""
    import ssl as _ssl
    client_id     = ConfigSistema.get('inter_client_id')
    client_secret = ConfigSistema.get('inter_client_secret')
    cert_path     = ConfigSistema.get('inter_cert_path')
    key_path      = ConfigSistema.get('inter_key_path')

    if not all([client_id, client_secret, cert_path, key_path]):
        raise ValueError('Credenciais do Banco Inter não configuradas.')

    import urllib.request, urllib.parse
    ctx = _ssl.create_default_context()
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)

    data = urllib.parse.urlencode({
        'client_id'    : client_id,
        'client_secret': client_secret,
        'grant_type'   : 'client_credentials',
        'scope'        : 'extrato.read boleto-cobranca.read',
    }).encode()

    req = urllib.request.Request(
        'https://cdpj.partners.bancointer.com.br/oauth/v2/token',
        data=data,
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        method='POST'
    )
    with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
        return _json.loads(resp.read())['access_token']


def buscar_boletos_inter(dias=60):
    """Busca boletos a pagar via API Banco Inter. Retorna (novos, erros)."""
    from datetime import date, timedelta
    import urllib.request, ssl as _ssl, json as _json

    try:
        token = _inter_token()
    except ValueError as e:
        return 0, [str(e)]
    except Exception as e:
        return 0, [f'Erro autenticação Inter: {e}']

    cert_path = ConfigSistema.get('inter_cert_path')
    key_path  = ConfigSistema.get('inter_key_path')
    ctx = _ssl.create_default_context()
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)

    data_ini = (date.today() - timedelta(days=dias)).strftime('%Y-%m-%d')
    data_fim = date.today().strftime('%Y-%m-%d')
    url = (f'https://cdpj.partners.bancointer.com.br/banking/v3/extrato'
           f'?dataInicio={data_ini}&dataFim={data_fim}')

    existentes = {b.inter_tx_id for b in Boleto.query.filter_by(origem='inter').all() if b.inter_tx_id}
    novos, erros = 0, []

    try:
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Content-Type' : 'application/json',
        })
        with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
            data = _json.loads(resp.read())

        for tx in data.get('transacoes', []):
            if tx.get('tipoOperacao') != 'D':   # débito = boleto a pagar
                continue
            tx_id = tx.get('idTransacao', '')
            if tx_id in existentes:
                continue

            venc_str = tx.get('dataVencimento') or tx.get('dataTransacao', '')
            venc = None
            for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
                try:
                    venc = datetime.strptime(venc_str, fmt).date()
                    break
                except Exception:
                    pass

            b = Boleto(
                beneficiario  = tx.get('nomeBeneficiario', tx.get('descricao', ''))[:200],
                valor         = float(tx.get('valor', 0)),
                data_vencimento = venc,
                origem        = 'inter',
                inter_tx_id   = tx_id,
                observacao    = tx.get('descricao', '')[:200],
            )
            db.session.add(b)
            novos += 1

        db.session.commit()
    except Exception as e:
        erros.append(f'Erro Inter API: {e}')

    return novos, erros


def _migrar_colunas():
    """Adiciona colunas novas ao banco existente sem perder dados."""
    db_path = str(_DATA / 'nerds.db')
    conn = sqlite3.connect(db_path)
    cur  = conn.cursor()
    migrações = [
        ('interpretes',   'email',               'VARCHAR(120) DEFAULT ""'),
        ('eventos',       'status_interprete',   'VARCHAR(20) DEFAULT "NAO_ENVIADO"'),
        ('eventos',       'token_confirmacao',   'VARCHAR(64) DEFAULT ""'),
        ('eventos',       'data_confirmacao',    'DATETIME'),
        # Pipeline NF
        ('notas_fiscais', 'relatorio_recebido',  'BOOLEAN DEFAULT 0'),
        ('notas_fiscais', 'empenho',             'VARCHAR(80) DEFAULT ""'),
        ('notas_fiscais', 'exige_certidoes',     'BOOLEAN DEFAULT 0'),
        ('notas_fiscais', 'nf_pedida_contador',  'BOOLEAN DEFAULT 0'),
        ('notas_fiscais', 'contador_enviou_nf',  'BOOLEAN DEFAULT 0'),
        ('notas_fiscais', 'nf_enviada_tomador',  'BOOLEAN DEFAULT 0'),
    ]
    for tabela, coluna, tipo in migrações:
        cur.execute(f"PRAGMA table_info({tabela})")
        colunas_existentes = [r[1] for r in cur.fetchall()]
        if coluna not in colunas_existentes:
            conn.execute(f'ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}')
            print(f'[OK] Coluna {tabela}.{coluna} adicionada.')
    conn.commit()
    conn.close()


def init_db():
    db.create_all()
    _migrar_colunas()
    if not Usuario.query.filter_by(username='joao').first():
        admin = Usuario(username='joao', nome='João Luiz', nivel='admin')
        admin.set_senha('nerds2026')
        db.session.add(admin)
        db.session.commit()
        print('[OK] Admin criado - usuario: joao | senha: nerds2026')
    print('[OK] Banco de dados pronto.')


# Inicializa o banco sempre que o módulo é carregado (dev e produção/gunicorn)
with app.app_context():
    init_db()

if __name__ == '__main__':
    _port = int(os.environ.get('PORT', 5000))
    _debug = os.environ.get('FLASK_DEBUG', 'true').lower() == 'true'
    print(f'[>>] Acesse: http://localhost:{_port}')
    app.run(debug=_debug, host='0.0.0.0', port=_port)
