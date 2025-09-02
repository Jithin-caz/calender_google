import os
os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'
import traceback
from datetime import datetime, timedelta
from flask import Flask, request, redirect, session, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from dotenv import load_dotenv
from functools import wraps

# Load environment variables
load_dotenv()

app = Flask(__name__)
# Allow requests from your frontend, and allow cookies to be sent
CORS(app, supports_credentials=True, origins=["http://127.0.0.1:5500", "http://localhost:5500"])


app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-key')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///tasks.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# --- ADDED THIS LINE --- to make the cookie's path explicit.
app.config['SESSION_COOKIE_PATH'] = '/'


db = SQLAlchemy(app)

# Define the frontend URL for redirects
FRONTEND_URL = os.environ.get('FRONTEND_URL', 'http://127.0.0.1:5500')


# Google OAuth2 Configuration (Unchanged)
GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET')
GOOGLE_REDIRECT_URI = os.environ.get('GOOGLE_REDIRECT_URI')
GOOGLE_SCOPES = [
    'openid',
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/userinfo.email',
    'https://www.googleapis.com/auth/userinfo.profile'
]

# --- DATABASE MODELS (Unchanged) ---
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    google_id = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    picture = db.Column(db.String(200))
    access_token = db.Column(db.Text)
    refresh_token = db.Column(db.Text)
    token_expires_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    tasks = db.relationship('Task', backref='user', lazy=True, cascade='all, delete-orphan')

class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    start_datetime = db.Column(db.DateTime, nullable=False)
    end_datetime = db.Column(db.DateTime, nullable=False)
    location = db.Column(db.String(200))
    google_event_id = db.Column(db.String(100))
    status = db.Column(db.String(20), default='active')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

# --- DECORATORS & HELPERS (Unchanged) ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return jsonify({'error': 'Authentication required'}), 401
        return f(*args, **kwargs)
    return decorated_function

def get_google_credentials(user_id):
    user = User.query.get(user_id)
    if not user or not user.access_token: return None
    credentials = Credentials(token=user.access_token, refresh_token=user.refresh_token, token_uri="https://oauth2.googleapis.com/token", client_id=GOOGLE_CLIENT_ID, client_secret=GOOGLE_CLIENT_SECRET, scopes=GOOGLE_SCOPES)
    if credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
            user.access_token = credentials.token
            if credentials.refresh_token: user.refresh_token = credentials.refresh_token
            user.token_expires_at = credentials.expiry
            db.session.commit()
        except Exception as e:
            print(f"Token refresh failed: {e}")
            return None
    return credentials

def create_google_event(user_id, event_data):
    credentials = get_google_credentials(user_id)
    if not credentials: return None
    try:
        service = build('calendar', 'v3', credentials=credentials)
        event = {'summary': event_data.get('title'),'description': event_data.get('description', ''),'location': event_data.get('location', ''),'start': {'dateTime': event_data.get('start_datetime'),'timeZone': 'UTC',},'end': {'dateTime': event_data.get('end_datetime'),'timeZone': 'UTC',},}
        return service.events().insert(calendarId='primary', body=event).execute()
    except HttpError as error:
        print(f'Google Calendar API error in create_google_event: {error}')
        return None

def update_google_event(user_id, event_id, event_data):
    credentials = get_google_credentials(user_id)
    if not credentials: return None
    try:
        service = build('calendar', 'v3', credentials=credentials)
        event = {'summary': event_data.get('title'), 'description': event_data.get('description', ''), 'location': event_data.get('location', ''), 'start': {'dateTime': event_data.get('start_datetime'), 'timeZone': 'UTC',}, 'end': {'dateTime': event_data.get('end_datetime'), 'timeZone': 'UTC',},}
        return service.events().update(calendarId='primary', eventId=event_id, body=event).execute()
    except HttpError as error:
        print(f'Google Calendar API error in update_google_event: {error}')
        return None

def delete_google_event(user_id, event_id):
    credentials = get_google_credentials(user_id)
    if not credentials: return False
    try:
        service = build('calendar', 'v3', credentials=credentials)
        service.events().delete(calendarId='primary', eventId=event_id).execute()
        return True
    except HttpError as error:
        print(f'Google Calendar API error in delete_google_event: {error}')
        return False

# --- API ROUTES ---

@app.route('/api/user')
@login_required
def get_user():
    user = User.query.get(session['user_id'])
    return jsonify({
        'name': user.name,
        'email': user.email,
        'picture': user.picture
    })

# AUTHENTICATION ROUTES
@app.route('/auth/login')
def login():
    flow = Flow.from_client_config({"web": {"client_id": GOOGLE_CLIENT_ID, "client_secret": GOOGLE_CLIENT_SECRET, "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": [GOOGLE_REDIRECT_URI]}}, scopes=GOOGLE_SCOPES)
    flow.redirect_uri = GOOGLE_REDIRECT_URI
    authorization_url, state = flow.authorization_url(access_type='offline', include_granted_scopes='true')
    session['oauth_state'] = state
    return redirect(authorization_url)

@app.route('/auth/callback')
def callback():
    if 'oauth_state' not in session:
        return redirect(f"{FRONTEND_URL}?error=oauth_state_missing")
    
    flow = Flow.from_client_config({"web": {"client_id": GOOGLE_CLIENT_ID, "client_secret": GOOGLE_CLIENT_SECRET, "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": [GOOGLE_REDIRECT_URI]}}, scopes=GOOGLE_SCOPES, state=session['oauth_state'])
    flow.redirect_uri = GOOGLE_REDIRECT_URI
    
    try:
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials
        service = build('oauth2', 'v2', credentials=credentials)
        user_info = service.userinfo().get().execute()
        
        user = User.query.filter_by(google_id=user_info['id']).first()
        if not user:
            user = User(google_id=user_info['id'], email=user_info['email'], name=user_info['name'], picture=user_info.get('picture'))
            db.session.add(user)
        
        user.access_token = credentials.token
        user.refresh_token = credentials.refresh_token
        user.token_expires_at = credentials.expiry
        db.session.commit()
        
        session['user_id'] = user.id
        session.permanent = True
        
        return redirect(FRONTEND_URL)
    
    except Exception as e:
        print("--- ERROR IN AUTH CALLBACK ---")
        traceback.print_exc()
        print("----------------------------")
        return redirect(f"{FRONTEND_URL}?error=login_failed")

@app.route('/auth/logout')
def logout():
    session.clear()
    return jsonify({'message': 'Successfully logged out'})

# --- TASK API ROUTES ---
@app.route('/api/tasks', methods=['GET'])
@login_required
def get_tasks():
    tasks = Task.query.filter_by(user_id=session['user_id']).order_by(Task.start_datetime.asc()).all()
    return jsonify([{'id': task.id, 'title': task.title, 'description': task.description, 'start_datetime': task.start_datetime.isoformat(), 'end_datetime': task.end_datetime.isoformat(), 'location': task.location, 'status': task.status, 'google_event_id': task.google_event_id} for task in tasks])

@app.route('/api/tasks', methods=['POST'])
@login_required
def create_task():
    data = request.get_json()
    if not data or not data.get('title') or not data.get('start_datetime') or not data.get('end_datetime'):
        return jsonify({'error': 'Missing required fields'}), 400
    try:
        start_datetime = datetime.fromisoformat(data['start_datetime'].replace('Z', '+00:00'))
        end_datetime = datetime.fromisoformat(data['end_datetime'].replace('Z', '+00:00'))
        task = Task(user_id=session['user_id'], title=data['title'], description=data.get('description', ''), start_datetime=start_datetime, end_datetime=end_datetime, location=data.get('location', ''))
        db.session.add(task)
        db.session.commit()
        event_data = {'title': task.title, 'description': task.description, 'location': task.location, 'start_datetime': task.start_datetime.isoformat(), 'end_datetime': task.end_datetime.isoformat()}
        google_event = create_google_event(session['user_id'], event_data)
        if google_event:
            task.google_event_id = google_event['id']
            db.session.commit()
        return jsonify({'id': task.id, 'title': task.title, 'description': task.description, 'start_datetime': task.start_datetime.isoformat(), 'end_datetime': task.end_datetime.isoformat(), 'location': task.location, 'status': task.status, 'google_event_id': task.google_event_id}), 201
    except Exception as e:
        db.session.rollback()
        # --- MODIFIED --- Added detailed error printing
        print("--- ERROR IN CREATE TASK ---")
        traceback.print_exc()
        print("--------------------------")
        return jsonify({'error': str(e)}), 500

@app.route('/api/tasks/<int:task_id>', methods=['PUT'])
@login_required
def update_task(task_id):
    task = Task.query.filter_by(id=task_id, user_id=session['user_id']).first()
    if not task: return jsonify({'error': 'Task not found'}), 404
    data = request.get_json()
    try:
        if 'title' in data: task.title = data['title']
        if 'description' in data: task.description = data['description']
        if 'location' in data: task.location = data['location']
        if 'start_datetime' in data: task.start_datetime = datetime.fromisoformat(data['start_datetime'].replace('Z', '+00:00'))
        if 'end_datetime' in data: task.end_datetime = datetime.fromisoformat(data['end_datetime'].replace('Z', '+00:00'))
        if 'status' in data: task.status = data['status']
        task.updated_at = datetime.utcnow()
        if task.google_event_id:
            event_data = {'title': task.title, 'description': task.description, 'location': task.location, 'start_datetime': task.start_datetime.isoformat(), 'end_datetime': task.end_datetime.isoformat()}
            update_google_event(session['user_id'], task.google_event_id, event_data)
        db.session.commit()
        return jsonify({'id': task.id, 'title': task.title, 'description': task.description, 'start_datetime': task.start_datetime.isoformat(), 'end_datetime': task.end_datetime.isoformat(), 'location': task.location, 'status': task.status, 'google_event_id': task.google_event_id})
    except Exception as e:
        db.session.rollback()
        # --- MODIFIED --- Added detailed error printing
        print("--- ERROR IN UPDATE TASK ---")
        traceback.print_exc()
        print("--------------------------")
        return jsonify({'error': str(e)}), 500

@app.route('/api/tasks/<int:task_id>', methods=['DELETE'])
@login_required
def delete_task(task_id):
    task = Task.query.filter_by(id=task_id, user_id=session['user_id']).first()
    if not task: return jsonify({'error': 'Task not found'}), 404
    try:
        if task.google_event_id:
            delete_google_event(session['user_id'], task.google_event_id)
        db.session.delete(task)
        db.session.commit()
        return jsonify({'message': 'Task deleted successfully'})
    except Exception as e:
        db.session.rollback()
        # --- MODIFIED --- Added detailed error printing
        print("--- ERROR IN DELETE TASK ---")
        traceback.print_exc()
        print("--------------------------")
        return jsonify({'error': str(e)}), 500

# Initialize database
with app.app_context():
    db.create_all()

if __name__ == '__main__':
    app.run(debug=True, port=int(os.environ.get('PORT', 5000)))

