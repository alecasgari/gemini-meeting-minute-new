# =========================================
#          IMPORTS SECTION
# =========================================
import os
import io
import json
import uuid
import time
import datetime
import unicodedata
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from flask import (Flask, render_template, redirect, url_for,
                   flash, request, abort, session, jsonify, has_request_context)
from flask_sqlalchemy import SQLAlchemy
from flask_bcrypt import Bcrypt
from flask_login import (LoginManager, login_user, current_user,
                         logout_user, login_required, UserMixin)
from flask_wtf import FlaskForm
from flask_wtf.csrf import CSRFProtect, CSRFError
from flask_babel import Babel, _, lazy_gettext as _l, get_locale
from wtforms import (Form, StringField, PasswordField, BooleanField,
                     SubmitField, TextAreaField, FieldList, FormField, SelectField)
from wtforms.fields import DateField, HiddenField
from wtforms.validators import (DataRequired, Length, EqualTo,
                            ValidationError, Optional)
from sqlalchemy import text, inspect, event
from sqlalchemy.pool import NullPool
from werkzeug.middleware.proxy_fix import ProxyFix
from PIL import Image, UnidentifiedImageError
Image.MAX_IMAGE_PIXELS = 20_000_000

# ===========================
# =========================================
#          END IMPORTS SECTION
# =========================================

# --- Create Flask App Instance ---
app = Flask(__name__)

def _env_flag(name, default=False):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')

# --- App Configuration ---
_secret = os.environ.get('SECRET_KEY', '').strip()
if not _secret:
    raise SystemExit('SECRET_KEY environment variable is required and must be non-empty.')
app.config['SECRET_KEY'] = _secret
_cookie_secure = _env_flag('SESSION_COOKIE_SECURE', default=True)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = _cookie_secure
app.config['REMEMBER_COOKIE_HTTPONLY'] = True
app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'
app.config['REMEMBER_COOKIE_SECURE'] = _cookie_secure
app.config['REMEMBER_COOKIE_DURATION'] = datetime.timedelta(days=30)
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

basedir = os.path.abspath(os.path.dirname(__file__))
# Ensure instance folder exists for persistent SQLite DB
instance_dir = os.path.join(basedir, 'instance')
os.makedirs(instance_dir, exist_ok=True)
_db_path = os.environ.get('MEETING_DB_PATH', '').strip() or os.path.join(instance_dir, 'site.db')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + _db_path
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'poolclass': NullPool,
    'connect_args': {'check_same_thread': False, 'timeout': 30},
}
app.config['UPLOAD_FOLDER'] = os.path.join(basedir, 'static', 'images', 'custom')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
app.config['AVATAR_UPLOAD_FOLDER'] = os.path.join(basedir, 'static', 'images', 'avatars')
os.makedirs(app.config['AVATAR_UPLOAD_FOLDER'], exist_ok=True)
MAX_IMAGE_BYTES = 4 * 1024 * 1024
app.config['LANGUAGES'] = {
    'en': 'English',
    'fa': 'فارسی'
}
app.config['BABEL_DEFAULT_LOCALE'] = 'fa'
TEHRAN = ZoneInfo('Asia/Tehran')
MIN_PASSWORD_LENGTH = 12
LOGO_MAPPING = {
    'Tina ERP': 'tina_erp.png',
    'Rabe Al Mustaqbal': 'rabe_al_mustaqbal.png',
    'Rahkar Gasht': 'rahkar_gasht.png',
    'EazyMig': 'eazymig.png',
    'Abu Dhabi': 'abu_dhabi.png',
    'Other': 'default_logo.png',
}
COMPANIES = list(LOGO_MAPPING.keys())
_LOGIN_ATTEMPTS = {}
_LOGIN_WINDOW_SECONDS = 15 * 60
_LOGIN_MAX_ATTEMPTS = 8

# --- Initialize Extensions (without app object first) ---
db = SQLAlchemy()
bcrypt = Bcrypt()
login_manager = LoginManager()
babel = Babel()

def registration_enabled():
    return _env_flag('ALLOW_REGISTRATION', default=False)

def _user_attr(name):
    try:
        if has_request_context() and getattr(current_user, 'is_authenticated', False):
            return getattr(current_user, name, None)
    except Exception:
        return None
    return None

# --- Define Babel Locale Selector Function ---
def select_locale():
    lang = _user_attr('language')
    if lang in app.config['LANGUAGES']:
        return lang
    lang = session.get('language') if has_request_context() else None
    if lang in app.config['LANGUAGES']:
        return lang
    return app.config['BABEL_DEFAULT_LOCALE']

def msg(en, fa):
    return fa if select_locale() == 'fa' else en

# --- Initialize Extensions WITH App Object ---
db.init_app(app)
bcrypt.init_app(app)
login_manager.init_app(app)
csrf = CSRFProtect()
csrf.init_app(app)
babel.init_app(app, locale_selector=select_locale)

def _sqlite_pragmas(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute('PRAGMA journal_mode=WAL')
    cursor.execute('PRAGMA busy_timeout=5000')
    cursor.execute('PRAGMA foreign_keys=ON')
    cursor.close()

with app.app_context():
    event.listen(db.engine, 'connect', _sqlite_pragmas)

# --- Lightweight migration to add 'company_logo' column if missing ---
def ensure_meeting_company_logo_column():
    try:
        with app.app_context():
            inspector = inspect(db.engine)
            cols = [c['name'] for c in inspector.get_columns('meeting')]
            if 'company_logo' not in cols:
                with db.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE meeting ADD COLUMN company_logo VARCHAR(255)"))
    except Exception:
        # Fail silently to avoid startup crash; user may recreate DB in dev
        pass

ensure_meeting_company_logo_column()

def ensure_meeting_company_other_name_column():
    try:
        with app.app_context():
            inspector = inspect(db.engine)
            cols = [c['name'] for c in inspector.get_columns('meeting')]
            if 'company_other_name' not in cols:
                with db.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE meeting ADD COLUMN company_other_name VARCHAR(120)"))
    except Exception:
        pass

ensure_meeting_company_other_name_column()

# --- Lightweight migration for user extra columns ---
def ensure_user_extra_columns():
    try:
        with app.app_context():
            inspector = inspect(db.engine)
            cols = [c['name'] for c in inspector.get_columns('user')]
            with db.engine.begin() as conn:
                if 'display_name' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN display_name VARCHAR(50)"))
                if 'email' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN email VARCHAR(120)"))
                if 'avatar_path' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN avatar_path VARCHAR(255)"))
                if 'language' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN language VARCHAR(8)"))
                if 'ui_font_fa' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN ui_font_fa VARCHAR(64)"))
                if 'ui_font_en' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN ui_font_en VARCHAR(64)"))
                if 'ui_theme' not in cols:
                    conn.execute(text("ALTER TABLE user ADD COLUMN ui_theme VARCHAR(16)"))
    except Exception:
        pass

ensure_user_extra_columns()

# --- Font discovery helpers and context ---
def discover_fa_fonts():
    fonts_dir = os.path.join(basedir, 'static', 'fonts')
    families = {}
    if not os.path.isdir(fonts_dir):
        return families
    for fname in os.listdir(fonts_dir):
        lower = fname.lower()
        if not (lower.endswith('.woff2') or lower.endswith('.ttf')):
            continue
        # Expect pattern Family-Weight.ext
        parts = fname.rsplit('-', 1)
        if len(parts) != 2:
            continue
        family = parts[0]
        weight_part = parts[1].split('.') [0]
        weight_key = 'regular' if weight_part.lower().startswith('regular') else ('bold' if weight_part.lower().startswith('bold') else None)
        if weight_key is None:
            continue
        fam = families.setdefault(family, {})
        fam[weight_key] = fname
    return families

GOOGLE_FONTS = {
    'Inter': 'https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap',
    'Roboto': 'https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&display=swap',
    'Source Sans 3': 'https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700&display=swap',
    'Nunito': 'https://fonts.googleapis.com/css2?family=Nunito:wght@400;600;700&display=swap',
    'Poppins': 'https://fonts.googleapis.com/css2?family=Poppins:wght@400;600;700&display=swap',
}

FA_FONT_DISPLAY = {
    'Vazirmatn': 'وزیرمتن',
    'IRANYekanX': 'ایران‌یکان ایکس',
    'Dana': 'دانا',
    'PeydaWeb': 'پیدا',
    'Pelak': 'پلاک',
    'ModamWeb': 'مدام',
    'AbarMid': 'آبار مید',
}

# --- Inject locale and UI prefs into Template Context ---
@app.context_processor
def inject_locale():
    def pnum(value):
        if value is None:
            return ''
        try:
            s = str(value)
        except Exception:
            s = value
        return s.translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))

    current_lang = select_locale()
    ui_font_fa = _user_attr('ui_font_fa') or session.get('ui_font_fa', 'Vazirmatn')
    ui_font_en = _user_attr('ui_font_en') or session.get('ui_font_en', 'Inter')
    ui_theme = _user_attr('ui_theme')
    fa_fonts = discover_fa_fonts()
    selected_fa_files = fa_fonts.get(ui_font_fa)
    fa_regular_url = None; fa_bold_url = None
    fa_regular_format = None; fa_bold_format = None
    if selected_fa_files:
        if 'regular' in selected_fa_files:
            fa_regular_url = url_for('static', filename=f"fonts/{selected_fa_files['regular']}")
            fa_regular_format = 'woff2' if selected_fa_files['regular'].lower().endswith('.woff2') else 'truetype'
        if 'bold' in selected_fa_files:
            fa_bold_url = url_for('static', filename=f"fonts/{selected_fa_files['bold']}")
            fa_bold_format = 'woff2' if selected_fa_files['bold'].lower().endswith('.woff2') else 'truetype'

    en_font_css = GOOGLE_FONTS.get(ui_font_en)

    # Build FA font options with Persian labels
    fa_fonts_options = []
    for fam in fa_fonts.keys():
        label = FA_FONT_DISPLAY.get(fam, fam)
        fa_fonts_options.append({'id': fam, 'label': label})

    return dict(
        current_locale=current_lang,
        pnum=pnum,
        ui_font_fa=ui_font_fa,
        ui_font_en=ui_font_en,
        ui_theme=ui_theme,
        allow_registration=registration_enabled(),
        format_local=format_local,
        format_jalali=format_jalali,
        fa_regular_url=fa_regular_url,
        fa_bold_url=fa_bold_url,
        fa_regular_format=fa_regular_format,
        fa_bold_format=fa_bold_format,
        en_font_css=en_font_css,
        available_fa_fonts=fa_fonts_options,
        available_en_fonts=list(GOOGLE_FONTS.keys()),
    )

# --- Gregorian → Jalali conversion (no extra deps) ---
def gregorian_to_jalali(gy: int, gm: int, gd: int):
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 - 80 + gd + g_d_m[gm - 1]
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd

def format_jalali(d: datetime.datetime) -> str:
    jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
    return f"{jy:04d}-{jm:02d}-{jd:02d}"

def today_tehran():
    return datetime.datetime.now(TEHRAN).date()

def utcnow_naive():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

def format_local(dt):
    if not dt:
        return ''
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(TEHRAN).strftime('%Y-%m-%d %H:%M')

def normalize_digits(value):
    if not value:
        return ''
    return str(value).translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'))

def is_safe_redirect(target):
    if not target:
        return False
    host = urlsplit(request.host_url)
    dest = urlsplit(urljoin(request.host_url, target))
    return dest.scheme in ('http', 'https') and dest.netloc == host.netloc

def client_ip():
    for header in ('CF-Connecting-IP', 'X-Real-IP'):
        raw = request.headers.get(header)
        if raw:
            return raw.split(',')[0].strip()
    return request.remote_addr or 'unknown'

def login_rate_limited(ip):
    now = time.time()
    attempts = [t for t in _LOGIN_ATTEMPTS.get(ip, []) if now - t < _LOGIN_WINDOW_SECONDS]
    if attempts:
        _LOGIN_ATTEMPTS[ip] = attempts
    elif ip in _LOGIN_ATTEMPTS:
        _LOGIN_ATTEMPTS.pop(ip, None)
    return len(attempts) >= _LOGIN_MAX_ATTEMPTS

def record_login_failure(ip):
    _LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())

def clear_login_failures(ip):
    _LOGIN_ATTEMPTS.pop(ip, None)

def item_is_done(it):
    if not isinstance(it, dict):
        return False
    return bool(it.get('is_done')) or str(it.get('status', '')).lower() in ('done', 'closed', 'completed', 'true', '1')

def company_display_name(meeting):
    if meeting.company == 'Other' and meeting.company_other_name:
        return meeting.company_other_name
    return meeting.company

def resolve_logo_filename(meeting):
    default_logo_filename = 'default_logo.png'
    custom = getattr(meeting, 'company_logo', None)
    if custom:
        custom = str(custom).replace('\\', '/')
        if '..' in custom or custom.startswith('/'):
            custom = None
    logo_filename = custom or LOGO_MAPPING.get(meeting.company, default_logo_filename) or default_logo_filename
    logo_path = os.path.join(basedir, 'static', 'images', logo_filename)
    if not os.path.isfile(logo_path):
        fallback = os.path.join(basedir, 'static', 'images', default_logo_filename)
        logo_filename = default_logo_filename if os.path.isfile(fallback) else None
    return logo_filename

def save_image_upload(file_storage, folder):
    if not file_storage or not file_storage.filename:
        return None
    data = file_storage.read(MAX_IMAGE_BYTES + 1)
    if not data:
        return None
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('too_large')
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValueError('invalid_image')
    if image.width * image.height > 20_000_000:
        raise ValueError('invalid_image')
    if getattr(image, 'is_animated', False):
        image.seek(0)
    has_alpha = image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info)
    if has_alpha:
        image = image.convert('RGBA')
        ext, fmt, kwargs = '.png', 'PNG', {'optimize': True}
    else:
        image = image.convert('RGB')
        ext, fmt, kwargs = '.jpg', 'JPEG', {'quality': 85, 'optimize': True}
    name = uuid.uuid4().hex + ext
    image.save(os.path.join(folder, name), fmt, **kwargs)
    return name

def delete_managed_upload(relpath, kind):
    if not relpath:
        return
    relpath = str(relpath).replace('\\', '/')
    prefix = 'custom/' if kind == 'logo' else 'avatars/'
    if '..' in relpath or not relpath.startswith(prefix):
        return
    root = os.path.realpath(os.path.join(basedir, 'static', 'images', prefix.rstrip('/')))
    full = os.path.realpath(os.path.join(basedir, 'static', 'images', relpath))
    if full.startswith(root + os.sep) and os.path.isfile(full):
        try:
            os.remove(full)
        except OSError:
            pass

def filtered_string_list(values):
    return [item.strip() for item in (values or []) if isinstance(item, str) and item.strip()]

def serialize_action_items(form_items, previous_json, attendees):
    try:
        previous = json.loads(previous_json or '[]')
    except Exception:
        previous = []
    by_id = {}
    for it in previous:
        if isinstance(it, dict) and it.get('id'):
            by_id[str(it['id'])] = it
    serializable = []
    for item in form_items or []:
        if not isinstance(item, dict):
            continue
        desc = (item.get('description') or '')
        desc = desc.strip() if isinstance(desc, str) else str(desc).strip()
        assigned = (item.get('assigned_to') or '')
        assigned = assigned.strip() if isinstance(assigned, str) else str(assigned).strip()
        deadline = item.get('deadline')
        if isinstance(deadline, datetime.date):
            deadline = deadline.isoformat()
        elif deadline:
            deadline = str(deadline).strip()
        else:
            deadline = ''
        if assigned and assigned not in attendees:
            assigned = ''
        if not desc and not assigned and not deadline:
            continue
        item_id = str(item.get('id') or '').strip() or uuid.uuid4().hex
        prev = by_id.get(item_id, {})
        done = item_is_done(prev) if prev else False
        row = {
            'id': item_id,
            'description': desc,
            'assigned_to': assigned,
            'deadline': deadline or None,
            'is_done': done,
            'done_at': prev.get('done_at') if done else None,
        }
        if prev.get('status'):
            row['status'] = prev.get('status')
        serializable.append(row)
    return serializable

def action_stats(items, today=None):
    today = today or today_tehran()
    total = done = overdue = 0
    for it in items or []:
        if not isinstance(it, dict):
            continue
        total += 1
        if item_is_done(it):
            done += 1
            continue
        dl = it.get('deadline')
        try:
            if dl and datetime.date.fromisoformat(str(dl)[:10]) < today:
                overdue += 1
        except Exception:
            pass
    return total, done, overdue

def password_matches(user, raw):
    raw = raw or ''
    if bcrypt.check_password_hash(user.password_hash, raw.strip()):
        return True
    if raw.strip() != raw and bcrypt.check_password_hash(user.password_hash, raw):
        return True
    return False

def adopt_user_prefs(user, lang=None, font_fa=None, font_en=None):
    changed = False
    if not user.language and lang in app.config['LANGUAGES']:
        user.language = lang
        changed = True
    if not user.language:
        user.language = 'fa'
        changed = True
    families = discover_fa_fonts()
    if not user.ui_font_fa and font_fa in families:
        user.ui_font_fa = font_fa
        changed = True
    if not user.ui_font_en and font_en in GOOGLE_FONTS:
        user.ui_font_en = font_en
        changed = True
    if changed:
        db.session.commit()
    session['language'] = user.language or 'fa'
    if user.ui_font_fa:
        session['ui_font_fa'] = user.ui_font_fa
    if user.ui_font_en:
        session['ui_font_en'] = user.ui_font_en

def ensure_action_item_ids():
    changed = False
    for meeting in Meeting.query.all():
        try:
            items = json.loads(meeting.action_items or '[]')
        except Exception:
            continue
        if not isinstance(items, list):
            continue
        updated = False
        for it in items:
            if isinstance(it, dict) and not it.get('id'):
                it['id'] = uuid.uuid4().hex
                updated = True
        if updated:
            meeting.action_items = json.dumps(items, ensure_ascii=False)
            changed = True
    if changed:
        db.session.commit()

# --- Configure Login Manager ---
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20), unique=True, nullable=False)
    password_hash = db.Column(db.String(60), nullable=False)
    display_name = db.Column(db.String(50), nullable=True)
    email = db.Column(db.String(120), nullable=True)
    avatar_path = db.Column(db.String(255), nullable=True)
    language = db.Column(db.String(8), nullable=True)
    ui_font_fa = db.Column(db.String(64), nullable=True)
    ui_font_en = db.Column(db.String(64), nullable=True)
    ui_theme = db.Column(db.String(16), nullable=True)
    meetings = db.relationship('Meeting', backref='author', lazy=True)
    def __repr__(self): return f"User('{self.username}')"

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

login_manager.login_view = 'login'
login_manager.login_message_category = 'info'
# --- End Extension Initialization and Configuration ---


# === Model Definitions ===
class Meeting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    meeting_date = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    attendees = db.Column(db.Text, nullable=True)
    agenda = db.Column(db.Text, nullable=False)
    minutes = db.Column(db.Text, nullable=True)
    action_items = db.Column(db.Text, nullable=True)
    date_posted = db.Column(db.DateTime, nullable=False, default=utcnow_naive)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    company = db.Column(db.String(100), nullable=True)
    company_logo = db.Column(db.String(255), nullable=True)
    company_other_name = db.Column(db.String(120), nullable=True)
    def __repr__(self): return f"Meeting('{self.title}', '{self.meeting_date}', Company: '{self.company}')"

def get_meeting_or_404(meeting_id):
    meeting = db.session.get(Meeting, meeting_id)
    if meeting is None:
        abort(404)
    return meeting

# === Form Definitions (Using _l directly inside class definitions) ===
class RegistrationForm(FlaskForm):
    username = StringField(_l('Username'),
                           validators=[DataRequired(), Length(min=2, max=20)])
    password = PasswordField(_l('Password'), validators=[DataRequired(), Length(min=MIN_PASSWORD_LENGTH, max=128)])
    confirm_password = PasswordField(_l('Confirm Password'),
                                     validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField(_l('Sign Up'))

    def validate_username(self, username):
        cleaned = unicodedata.normalize('NFKC', username.data or '').strip().lower()
        user = User.query.filter(db.func.lower(User.username) == cleaned).first()
        if user:
            raise ValidationError(_l('That username is already taken. Please choose a different one.'))

class LoginForm(FlaskForm):
    username = StringField(_l('Username'), validators=[DataRequired()])
    password = PasswordField(_l('Password'), validators=[DataRequired()])
    remember = BooleanField(_l('Remember Me'))
    submit = SubmitField(_l('Login'))

class ActionItemForm(Form):
    id = HiddenField(_l('Id'))
    description = TextAreaField(_l('Description'))
    assigned_to = StringField(_l('Assigned To'))
    deadline = DateField(_l('Deadline'), format='%Y-%m-%d', validators=[Optional()])

class MeetingForm(FlaskForm):
    title = StringField(_l('Title'), validators=[DataRequired()])
    meeting_date = DateField(_l('Meeting Date'), format='%Y-%m-%d', validators=[DataRequired()])
    company = SelectField(_l('Company'),
                          choices=[
                              ('Tina ERP', _l('Tina ERP')),
                              ('Rabe Al Mustaqbal', _l('Rabe Al Mustaqbal')),
                              ('Rahkar Gasht', _l('Rahkar Gasht')),
                              ('EazyMig', _l('EazyMig')),
                              ('Abu Dhabi', _l('Abu Dhabi')),
                              ('Other', _l('Other'))
                          ],
                          default='Tina ERP',
                          validators=[Optional()])
    attendees = FieldList(StringField(_l('Attendee')), min_entries=0, label=_l('Attendees'))
    agenda_items = FieldList(StringField(_l('Agenda Item')), min_entries=0, label=_l('Agenda Items'))
    minutes = TextAreaField(_l('Minutes'))
    action_items = FieldList(
        FormField(ActionItemForm),
        min_entries=0,
        label=_l('Action Items')
    )
    submit = SubmitField(_l('Save Meeting'))


# === Route Definitions (Using _ where needed) ===
@app.route('/')
def index():
    meeting_count = 0
    recent_meetings = []
    total_actions = 0
    overdue_actions = 0
    if current_user.is_authenticated:
        user_meetings = Meeting.query.filter_by(author=current_user).order_by(Meeting.meeting_date.desc()).all()
        meeting_count = len(user_meetings)
        recent_meetings = user_meetings[:5]
        today = today_tehran()
        for m in user_meetings:
            try:
                items = json.loads(m.action_items or '[]')
            except Exception:
                items = []
            for it in items:
                if isinstance(it, dict):
                    total_actions += 1
                    # Skip overdue if already done
                    is_done = bool(it.get('is_done')) or str(it.get('status', '')).lower() in ('done','closed','completed','true','1')
                    if not is_done:
                        dl = it.get('deadline')
                        try:
                            if dl and datetime.date.fromisoformat(dl) < today:
                                overdue_actions += 1
                        except Exception:
                            pass
    return render_template('index.html', title=_('Home'), meeting_count=meeting_count, recent_meetings=recent_meetings, total_actions=total_actions, overdue_actions=overdue_actions)

@app.route('/set_language/<lang_code>', methods=['POST'])
def set_language(lang_code):
    if lang_code in app.config['LANGUAGES'].keys():
        session['language'] = lang_code
        if current_user.is_authenticated:
            current_user.language = lang_code
            db.session.commit()
        flash(_('Language changed successfully.'), 'info')
    else:
        flash(_('Invalid language selected.'), 'warning')
    referrer = request.referrer if is_safe_redirect(request.referrer) else None
    if referrer: return redirect(referrer)
    else: return redirect(url_for('index'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    if not registration_enabled():
        flash(msg('Registration is closed.', 'ثبت‌نام بسته است.'), 'warning')
        return redirect(url_for('login'))
    form = RegistrationForm()
    if form.validate_on_submit():
        username = unicodedata.normalize('NFKC', form.username.data or '').strip()
        hashed_password = bcrypt.generate_password_hash(form.password.data.strip()).decode('utf-8')
        user = User(username=username, password_hash=hashed_password, language='fa')
        db.session.add(user); db.session.commit()
        flash(_('Account created for %(username)s! You can now log in.', username=username), 'success')
        return redirect(url_for('login'))
    return render_template('register.html', title=_('Register'), form=form)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated: return redirect(url_for('index'))
    form = LoginForm()
    if form.validate_on_submit():
        ip = client_ip()
        if login_rate_limited(ip):
            flash(msg('Too many login attempts. Try again in a few minutes.', 'تلاش‌های ورود بیش از حد است. چند دقیقه دیگر دوباره تلاش کنید.'), 'danger')
            return render_template('login.html', title=_('Login'), form=form)
        raw_username = form.username.data or ''
        # Normalize RTL/LTR and whitespace, and lowercase the username
        username_clean = unicodedata.normalize('NFKC', raw_username).strip().lower()
        user = User.query.filter(db.func.lower(User.username) == username_clean).first()
        if user and password_matches(user, form.password.data or ''):
            pending_lang = session.get('language')
            pending_fa = session.get('ui_font_fa')
            pending_en = session.get('ui_font_en')
            session.clear()
            clear_login_failures(ip)
            login_user(user, remember=form.remember.data)
            adopt_user_prefs(user, pending_lang, pending_fa, pending_en)
            next_page = request.args.get('next')
            flash(_('Login Successful!'), 'success')
            return redirect(next_page) if is_safe_redirect(next_page) else redirect(url_for('index'))
        record_login_failure(ip)
        flash(_('Login Unsuccessful. Please check username and password'), 'danger')
    return render_template('login.html', title=_('Login'), form=form)

@app.route('/logout', methods=['POST'])
@login_required
def logout():
    logout_user()
    flash(_('You have been logged out.'), 'success')
    return redirect(url_for('index'))

@app.route("/meeting/new", methods=['GET', 'POST'])
@login_required
def new_meeting():
    form = MeetingForm()
    if form.validate_on_submit():
        attendees_list_filtered = filtered_string_list(form.attendees.data)
        agenda_json_string = json.dumps(filtered_string_list(form.agenda_items.data), ensure_ascii=False)
        attendees_json_string = json.dumps(attendees_list_filtered, ensure_ascii=False)
        action_items_json_string = json.dumps(serialize_action_items(form.action_items.data, None, attendees_list_filtered), ensure_ascii=False)
        uploaded_logo_relpath = None
        if form.company.data == 'Other':
            file = request.files.get('company_logo')
            if file and file.filename:
                try:
                    stored = save_image_upload(file, app.config['UPLOAD_FOLDER'])
                except ValueError:
                    flash(msg('Logo must be a PNG, JPEG, or WebP image up to 4 MB.', 'لوگو باید تصویر PNG یا JPEG یا WebP تا ۴ مگابایت باشد.'), 'danger')
                    return render_template('create_meeting.html', title=_('New Meeting'), form=form, legend=_('New Meeting'))
                if stored:
                    uploaded_logo_relpath = f"custom/{stored}"
        other_name = (request.form.get('company_other_name') or '').strip() if form.company.data == 'Other' else None
        meeting = Meeting(title=form.title.data, meeting_date=form.meeting_date.data, attendees=attendees_json_string, agenda=agenda_json_string, minutes=form.minutes.data, action_items=action_items_json_string, company=form.company.data or 'Tina ERP', company_logo=uploaded_logo_relpath, company_other_name=other_name or None, author=current_user)
        db.session.add(meeting); db.session.commit()
        flash(_('Your meeting has been created!'), 'success')
        return redirect(url_for('meetings_list'))
    # Pass translated title and legend
    return render_template('create_meeting.html', title=_('New Meeting'), form=form, legend=_('New Meeting'))

@app.route("/meetings")
@login_required
def meetings_list():
    page = request.args.get('page', default=1, type=int)
    per_page = 9
    q = request.args.get('q', default='', type=str).strip()
    company_filter = request.args.get('company', default='', type=str).strip()
    date_from = normalize_digits(request.args.get('date_from', type=str) or '')
    date_to = normalize_digits(request.args.get('date_to', type=str) or '')
    status = request.args.get('status', default='', type=str).strip().lower()

    query = Meeting.query.filter_by(author=current_user)

    needles = []
    if q:
        needles.append(q)
        folded = normalize_digits(q)
        if folded != q:
            needles.append(folded)
    if needles:
        clauses = []
        for needle in needles:
            like = f"%{needle}%"
            clauses.extend([
                Meeting.title.ilike(like),
                Meeting.minutes.ilike(like),
                Meeting.attendees.ilike(like),
                Meeting.agenda.ilike(like),
                Meeting.action_items.ilike(like),
                Meeting.company.ilike(like),
                Meeting.company_other_name.ilike(like),
            ])
        query = query.filter(db.or_(*clauses))
    if company_filter:
        query = query.filter(Meeting.company == company_filter)
    try:
        if date_from:
            df = datetime.datetime.fromisoformat(date_from)
            query = query.filter(Meeting.meeting_date >= df)
    except Exception:
        pass
    try:
        if date_to:
            dt = datetime.datetime.fromisoformat(date_to) + datetime.timedelta(days=1)
            query = query.filter(Meeting.meeting_date < dt)
    except Exception:
        pass

    query = query.order_by(Meeting.meeting_date.desc())
    # Fetch all, then filter by action status in Python (JSON field)
    all_meetings = query.all()

    meetings_data_full = []
    today = today_tehran()
    for meeting in all_meetings:
        logo_filename = resolve_logo_filename(meeting)
        try:
            items = json.loads(meeting.action_items or '[]')
        except Exception:
            items = []
        total_actions_m, done_actions_m, overdue_actions_m = action_stats(items, today)
        try:
            jalali_date_str = format_jalali(meeting.meeting_date)
        except Exception:
            jalali_date_str = None

        meetings_data_full.append({
            'meeting': meeting,
            'logo_filename': logo_filename,
            'company_display': company_display_name(meeting),
            'meeting_date_jalali': jalali_date_str,
            'total_actions': total_actions_m,
            'done_actions': done_actions_m,
            'overdue_actions': overdue_actions_m
        })

    def match_status(d):
        if status == '' or status == 'all':
            return True
        ta = d['total_actions'] or 0
        da = d['done_actions'] or 0
        if status == 'overdue':
            return (d['overdue_actions'] or 0) > 0
        if status == 'done':
            return ta > 0 and da == ta
        if status == 'open':
            return ta > 0 and da < ta
        return True

    meetings_data_filtered = [d for d in meetings_data_full if match_status(d)]
    total = len(meetings_data_filtered)
    total_pages = (total + per_page - 1) // per_page
    start = (page - 1) * per_page
    end = start + per_page
    meetings_data = meetings_data_filtered[start:end]
    filters_active = bool(q or company_filter or date_from or date_to or status)

    return render_template('meetings.html', title=_('My Meetings'), meetings_data=meetings_data,
                           page=page, total_pages=total_pages, total=total, q=q,
                           company_filter=company_filter, date_from=date_from or '', date_to=date_to or '',
                           status=status, filters_active=filters_active,
                           companies=COMPANIES)

@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    if request.method == 'POST':
        section = request.form.get('section') or ''
        lang = select_locale()
        try:
            if section == 'profile':
                email = (request.form.get('email') or '').strip() or None
                if email and ('@' not in email or '.' not in email.split('@')[-1] or len(email) > 120):
                    flash(msg('Enter a valid email address.', 'یک ایمیل معتبر وارد کنید.'), 'warning')
                    return redirect(url_for('settings', tab='account'))
                current_user.display_name = (request.form.get('display_name') or '').strip()[:50] or None
                current_user.email = email
                db.session.commit()
                flash(_('Profile updated.'), 'success')
            elif section == 'password':
                current_pwd = request.form.get('current_password') or ''
                new_pwd = (request.form.get('new_password') or '').strip()
                confirm_pwd = (request.form.get('confirm_password') or '').strip()
                if not password_matches(current_user, current_pwd):
                    flash(_('Current password is incorrect.'), 'danger')
                elif len(new_pwd) < MIN_PASSWORD_LENGTH:
                    flash(msg(f'Password must be at least {MIN_PASSWORD_LENGTH} characters.', f'رمز باید حداقل {MIN_PASSWORD_LENGTH} نویسه باشد.'), 'warning')
                elif new_pwd != confirm_pwd:
                    flash(_('New passwords do not match.'), 'warning')
                else:
                    current_user.password_hash = bcrypt.generate_password_hash(new_pwd).decode('utf-8')
                    db.session.commit()
                    flash(_('Password changed successfully.'), 'success')
            elif section == 'avatar':
                file = request.files.get('avatar')
                if file and file.filename:
                    try:
                        stored = save_image_upload(file, app.config['AVATAR_UPLOAD_FOLDER'])
                    except ValueError:
                        flash(msg('Avatar must be a PNG, JPEG, or WebP image up to 4 MB.', 'آواتار باید تصویر PNG یا JPEG یا WebP تا ۴ مگابایت باشد.'), 'warning')
                        return redirect(url_for('settings', tab='account'))
                    if stored:
                        delete_managed_upload(current_user.avatar_path, 'avatar')
                        current_user.avatar_path = f"avatars/{stored}"
                        db.session.commit()
                        flash(_('Avatar updated.'), 'success')
            elif section == 'theme':
                chosen = (request.form.get('theme') or '').strip()
                if chosen in ('light', 'dark', 'auto'):
                    current_user.ui_theme = chosen
                    db.session.commit()
                    flash(msg('Theme saved.', 'پوسته ذخیره شد.'), 'success')
            else:
                if lang == 'fa':
                    chosen = request.form.get('ui_font_fa')
                    if chosen and chosen in discover_fa_fonts():
                        current_user.ui_font_fa = chosen
                        session['ui_font_fa'] = chosen
                        db.session.commit()
                        flash(_('Font updated successfully.'), 'success')
                else:
                    chosen = request.form.get('ui_font_en')
                    if chosen and chosen in GOOGLE_FONTS:
                        current_user.ui_font_en = chosen
                        session['ui_font_en'] = chosen
                        db.session.commit()
                        flash(_('Font updated successfully.'), 'success')
        except Exception:
            db.session.rollback()
            flash(_('Something went wrong. Please try again.'), 'danger')
        tab = 'account' if section in ('profile', 'password', 'avatar') else 'general'
        return redirect(url_for('settings', tab=request.args.get('tab') or tab))

    return render_template('settings.html', title=_('Settings'))

@app.route('/settings/theme', methods=['POST'])
@login_required
def set_theme():
    payload = request.get_json(silent=True) or request.form
    chosen = (payload.get('theme') or '').strip()
    if chosen not in ('light', 'dark', 'auto'):
        return jsonify({'ok': False}), 400
    current_user.ui_theme = chosen
    db.session.commit()
    return jsonify({'ok': True, 'theme': chosen})

@app.route("/meeting/<int:meeting_id>")
@login_required
def meeting_detail(meeting_id):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user: abort(403)
    try: agenda_list = json.loads(meeting.agenda or '[]')
    except: agenda_list = []
    try: attendees_list = json.loads(meeting.attendees or '[]')
    except: attendees_list = []
    try: action_items_list = json.loads(meeting.action_items or '[]')
    except: action_items_list = []

    today = today_tehran()
    total_actions, done_actions, overdue_actions = action_stats(action_items_list, today)
    logo_filename = resolve_logo_filename(meeting)
    try:
        jalali_date_str = format_jalali(meeting.meeting_date)
    except Exception:
        jalali_date_str = None
    return render_template('meeting_detail.html', title=meeting.title, meeting=meeting, agenda_list=agenda_list, attendees_list=attendees_list, action_items_list=action_items_list, logo_filename=logo_filename, total_actions=total_actions, done_actions=done_actions, overdue_actions=overdue_actions, meeting_date_jalali=jalali_date_str, today_iso=today.isoformat())

@app.route('/meeting/<int:meeting_id>/action/<int:item_index>/toggle_done', methods=['POST'])
@login_required
def toggle_action_done(meeting_id, item_index):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user:
        abort(403)
    try:
        items = json.loads(meeting.action_items or '[]')
    except Exception:
        items = []
    if not isinstance(items, list) or item_index < 0 or item_index >= len(items):
        return jsonify({'ok': False, 'error': 'index_out_of_range'}), 400
    item = items[item_index] if isinstance(items[item_index], dict) else {}
    if not item.get('id'):
        item['id'] = uuid.uuid4().hex
    current_done = item_is_done(item)
    target_done = not current_done
    item['is_done'] = target_done
    item['done_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat() if target_done else None
    items[item_index] = item
    meeting.action_items = json.dumps(items, ensure_ascii=False)
    db.session.commit()

    total, done, overdue = action_stats(items)
    return jsonify({'ok': True, 'is_done': target_done, 'counters': {'total': total, 'done': done, 'overdue': overdue}})

@app.route('/meeting/<int:meeting_id>/actions/bulk', methods=['POST'])
@login_required
def bulk_update_actions(meeting_id: int):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user:
        abort(403)
    try:
        payload = request.get_json(silent=True) or {}
        indices = payload.get('indices') or []
        target_done = bool(payload.get('done'))
    except Exception:
        return jsonify({'ok': False, 'error': 'bad_request'}), 400

    try:
        items = json.loads(meeting.action_items or '[]')
    except Exception:
        items = []

    updated = []
    for idx in indices:
        if not isinstance(idx, int) or idx < 0 or idx >= len(items):
            continue
        if not isinstance(items[idx], dict):
            continue
        item = items[idx]
        if not item.get('id'):
            item['id'] = uuid.uuid4().hex
        item['is_done'] = target_done
        item['done_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat() if target_done else None
        items[idx] = item
        updated.append(idx)

    meeting.action_items = json.dumps(items, ensure_ascii=False)
    db.session.commit()

    total, done, overdue = action_stats(items)
    return jsonify({'ok': True, 'updated': updated, 'counters': {'total': total, 'done': done, 'overdue': overdue}, 'done': target_done})

@app.route("/meeting/<int:meeting_id>/edit", methods=['GET', 'POST'])
@login_required
def edit_meeting(meeting_id):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user: abort(403)
    form = MeetingForm()
    if form.validate_on_submit():
        attendees_list_filtered = filtered_string_list(form.attendees.data)
        meeting.title = form.title.data
        meeting.meeting_date = form.meeting_date.data
        meeting.attendees = json.dumps(attendees_list_filtered, ensure_ascii=False)
        meeting.agenda = json.dumps(filtered_string_list(form.agenda_items.data), ensure_ascii=False)
        meeting.minutes = form.minutes.data
        meeting.action_items = json.dumps(serialize_action_items(form.action_items.data, meeting.action_items, attendees_list_filtered), ensure_ascii=False)
        meeting.company = form.company.data or 'Tina ERP'
        meeting.company_other_name = ((request.form.get('company_other_name') or '').strip() or None) if meeting.company == 'Other' else None
        if form.company.data == 'Other':
            file = request.files.get('company_logo')
            if file and file.filename:
                try:
                    stored = save_image_upload(file, app.config['UPLOAD_FOLDER'])
                except ValueError:
                    flash(msg('Logo must be a PNG, JPEG, or WebP image up to 4 MB.', 'لوگو باید تصویر PNG یا JPEG یا WebP تا ۴ مگابایت باشد.'), 'danger')
                    return redirect(url_for('edit_meeting', meeting_id=meeting.id))
                if stored:
                    delete_managed_upload(meeting.company_logo, 'logo')
                    meeting.company_logo = f"custom/{stored}"
        db.session.commit()
        flash(_('Your meeting has been updated!'), 'success')
        return redirect(url_for('meeting_detail', meeting_id=meeting.id))
    elif request.method == 'GET':
        # ... (GET logic) ...
        try: agenda_list = json.loads(meeting.agenda or '[]')
        except: agenda_list = []
        try: attendees_list = json.loads(meeting.attendees or '[]')
        except: attendees_list = []
        try: action_items_list = json.loads(meeting.action_items or '[]')
        except: action_items_list = []
        meeting_day = meeting.meeting_date.date() if isinstance(meeting.meeting_date, datetime.datetime) else meeting.meeting_date
        form.title.data = meeting.title; form.meeting_date.data = meeting_day; form.minutes.data = meeting.minutes; form.company.data = meeting.company or 'Tina ERP'
        while form.attendees.entries: form.attendees.pop_entry()
        for attendee in attendees_list: form.attendees.append_entry(attendee)
        while form.agenda_items.entries: form.agenda_items.pop_entry()
        for item in agenda_list: form.agenda_items.append_entry(item)
        while form.action_items.entries: form.action_items.pop_entry()
        for action_item_data in action_items_list:
            if 'deadline' in action_item_data and isinstance(action_item_data['deadline'], str):
                try: action_item_data['deadline'] = datetime.date.fromisoformat(action_item_data['deadline'])
                except (ValueError, TypeError): action_item_data['deadline'] = None
            elif 'deadline' not in action_item_data or not action_item_data['deadline']: action_item_data['deadline'] = None
            form.action_items.append_entry(action_item_data)
    # Pass translated title and legend
    return render_template('create_meeting.html', title=_('Edit Meeting'), form=form, legend=_('Edit Meeting'), company_other_name=meeting.company_other_name)

@app.route("/meeting/<int:meeting_id>/delete", methods=['POST'])
@login_required
def delete_meeting(meeting_id):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user: abort(403)
    db.session.delete(meeting)
    db.session.commit()
    flash(_('Your meeting has been deleted!'), 'success')
    return redirect(url_for('meetings_list'))
# ======================================

@app.route("/meeting/<int:meeting_id>/print")
@login_required
def print_meeting(meeting_id):
    meeting = get_meeting_or_404(meeting_id)
    if meeting.author != current_user:
        abort(403)

    # Prepare lists from JSON fields
    try:
        agenda_list = json.loads(meeting.agenda or '[]')
    except Exception:
        agenda_list = []
    try:
        attendees_list = json.loads(meeting.attendees or '[]')
    except Exception:
        attendees_list = []
    try:
        action_items_list = json.loads(meeting.action_items or '[]')
    except Exception:
        action_items_list = []

    # Language and direction
    lang = str(get_locale())
    text_dir = 'rtl' if lang == 'fa' else 'ltr'

    # Helper: Persian digits
    def to_persian_digits(value):
        mapping = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
        try:
            s = str(value)
        except Exception:
            s = value
        return s.translate(mapping) if lang == 'fa' else s

    logo_filename = resolve_logo_filename(meeting) or 'default_logo.png'
    logo_fs_path = os.path.join(basedir, 'static', 'images', logo_filename)

    ui_font_fa = _user_attr('ui_font_fa') or session.get('ui_font_fa', 'Vazirmatn')
    fa_fonts = discover_fa_fonts()
    selected_fa_files = fa_fonts.get(ui_font_fa) or {}
    
    # Get font URLs for web display
    fa_regular_url = None
    fa_bold_url = None
    fa_regular_format = None
    fa_bold_format = None
    if selected_fa_files:
        if 'regular' in selected_fa_files:
            fa_regular_url = url_for('static', filename=f"fonts/{selected_fa_files['regular']}")
            fa_regular_format = 'woff2' if selected_fa_files['regular'].lower().endswith('.woff2') else 'truetype'
        if 'bold' in selected_fa_files:
            fa_bold_url = url_for('static', filename=f"fonts/{selected_fa_files['bold']}")
            fa_bold_format = 'woff2' if selected_fa_files['bold'].lower().endswith('.woff2') else 'truetype'

    # Get logo URL
    logo_url = url_for('static', filename=f"images/{logo_filename}") if os.path.exists(logo_fs_path) else None

    # Prefer custom company name if present
    company_display = company_display_name(meeting)
    if company_display and meeting.company != 'Other':
        company_display = _(company_display)
    # Jalali date for display
    try:
        date_jalali = format_jalali(meeting.meeting_date)
    except Exception:
        date_jalali = None

    jalali_months = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
                     'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند']

    def jalali_long(d):
        jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
        return to_persian_digits(f"{jd} {jalali_months[jm - 1]} {jy}") if lang == 'fa' else f"{jd} {jalali_months[jm - 1]} {jy}"

    def date_label(value):
        """Action-item deadline: Jalali for fa, Gregorian for en. Accepts 'YYYY-MM-DD' or a date."""
        if not value:
            return ''
        d = value
        if isinstance(value, str):
            try:
                d = datetime.date.fromisoformat(normalize_digits(value).strip()[:10])
            except ValueError:
                return to_persian_digits(value)
        if lang == 'fa':
            jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
            return to_persian_digits(f"{jy:04d}/{jm:02d}/{jd:02d}")
        return d.strftime('%d %b %Y')

    try:
        md = meeting.meeting_date
        date_jalali_long = jalali_long(md)
        date_gregorian_long = md.strftime('%d %B %Y') if lang != 'fa' else to_persian_digits(md.strftime('%Y/%m/%d'))
    except Exception:
        date_jalali_long = date_gregorian_long = ''

    # One numbered item per non-empty line; drop a leading manual bullet ("- ", "• ", "* ")
    # so it doesn't double up with the item number.
    minutes_lines = []
    for ln in (meeting.minutes or '').splitlines():
        ln = ln.strip()
        if ln[:1] in ('-', '•', '*', '–', '—') and ln[1:2] in (' ', '\t'):
            ln = ln[2:].strip()
        if ln:
            minutes_lines.append(ln)

    return render_template(
        'pdf/meeting_print.html',
        meeting=meeting,
        agenda_list=agenda_list,
        attendees_list=attendees_list,
        action_items_list=action_items_list,
        text_dir=text_dir,
        lang=lang,
        company_display=company_display,
        date_jalali=date_jalali,
        date_jalali_long=date_jalali_long,
        date_gregorian_long=date_gregorian_long,
        date_label=date_label,
        minutes_lines=minutes_lines,
        pnum=to_persian_digits,
        logo_url=logo_url,
        fa_regular_url=fa_regular_url,
        fa_bold_url=fa_bold_url,
        fa_regular_format=fa_regular_format,
        fa_bold_format=fa_bold_format,
    )


# === Database Initialization ===
def create_tables():
    """Create database tables if they don't exist and backfill stable action ids."""
    with app.app_context():
        db.create_all()
        ensure_user_extra_columns()
        ensure_action_item_ids()

# Create tables on startup
create_tables()

@app.after_request
def set_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    return response

@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    flash(msg('The form expired. Please try again.', 'فرم منقضی شده است. دوباره تلاش کنید.'), 'warning')
    target = request.referrer if is_safe_redirect(request.referrer) else url_for('index')
    return redirect(target)

@app.errorhandler(413)
def handle_too_large(error):
    flash(msg('The uploaded file is too large.', 'حجم فایل بیش از حد مجاز است.'), 'danger')
    target = request.referrer if is_safe_redirect(request.referrer) else url_for('index')
    return redirect(target)

# === Main Execution Block ===
if __name__ == '__main__':
    app.run(debug=True)
