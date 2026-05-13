import os
import hashlib
import secrets
from functools import wraps
from flask import Blueprint, request, jsonify, session, redirect, render_template, url_for
from pathlib import Path

auth_bp = Blueprint('auth', __name__)

# Import from firebase_db instead of database.py
from firebase_db import (
    create_user, get_user_by_email, get_user_by_id, update_user
)

ADMIN_EMAIL = "visioniq@outlook.com"

def is_admin(email: str) -> bool:
    return email == ADMIN_EMAIL

def hash_password(password: str) -> str:
    """Hash a password for storing."""
    salt = secrets.token_hex(8)
    pwdhash = hashlib.pbkdf2_hmac(
        'sha256', 
        password.encode('utf-8'), 
        salt.encode('ascii'), 
        100000
    )
    return f"{salt}${pwdhash.hex()}"

def verify_password(stored_password: str, provided_password: str) -> bool:
    """Verify a stored password against one provided by user"""
    if not stored_password: return False
    try:
        salt, stored_pwdhash = stored_password.split('$')
        pwdhash = hashlib.pbkdf2_hmac(
            'sha256',
            provided_password.encode('utf-8'),
            salt.encode('ascii'),
            100000
        )
        return pwdhash.hex() == stored_pwdhash
    except ValueError:
        return False

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user_id = session.get("user_id")
        
        # 🔹 Validate User ID Type (Migration Fix)
        # Old SQLite sessions have int IDs. Firestore needs string IDs.
        if user_id is not None and not isinstance(user_id, str):
            session.clear()
            if request.path.startswith("/api") or request.path == "/detect":
                return jsonify({"error": "Session expired (migration). Please login again."}), 401
            return redirect(url_for("auth.login"))

        if not user_id:
            # 🔹 API request → return JSON
            if request.path.startswith("/api") or request.path == "/detect":
                return jsonify({"error": "Unauthorized"}), 401
            
            # 🔹 Page request → redirect
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    """Decorator to require admin privileges"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or not session.get('is_admin'):
            if request.headers.get('Content-Type') == 'application/json':
                return jsonify({"error": "Admin privileges required"}), 403
            return redirect('/') # Or admin login page
        return f(*args, **kwargs)
    return decorated_function


@auth_bp.route('/login', methods=['GET'])
def login_page():
    if 'user_id' in session:
        return redirect('/')
    return render_template('login.html')

@auth_bp.route('/register', methods=['GET'])
def register_page():
    if 'user_id' in session:
        return redirect('/')
    return render_template('register.html')

@auth_bp.route('/login', methods=['POST'])
def login():
    data = request.get_json()
    email = data.get('email')
    password = data.get('password')
    
    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400
    
    try:
        user = get_user_by_email(email)
        
        if not user or not verify_password(user.get("password_hash"), password):
            return jsonify({"error": "Invalid email or password"}), 401
        
        if user.get("is_suspended"):
            return jsonify({"error": "Account suspended. Contact admin."}), 403
        
        session['user_id'] = user["id"]
        session['user'] = user.get("name")
        session['is_admin'] = is_admin(user.get("email"))
        
        return jsonify({"message": "Login successful", "is_admin": session['is_admin']})
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500

@auth_bp.route('/register', methods=['POST'])
def register():
    data = request.get_json()
    name = data.get('name')
    email = data.get('email')
    password = data.get('password')
    
    # New Fields
    company_name = data.get('company_name')
    company_logo = data.get('company_logo') # URL from frontend search
    phone = data.get('phone')
    location = data.get('location')
    
    # Subscription defaults
    import datetime
    subscription_plan = "Basic"
    today_str = str(datetime.date.today())

    
    if not all([name, email, password]):
        return jsonify({"error": "All fields are required"}), 400
    
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    
    try:
        # Check if email already exists
        if get_user_by_email(email):
            return jsonify({"error": "Email already registered"}), 409
            
        # Create new user
        password_hash = hash_password(password)
        
        new_user = {
            "name": name,
            "email": email,
            "password_hash": password_hash,
            "company_name": company_name,
            "company_logo_url": company_logo,
            "phone": phone,
            "location": location,
            "subscription_plan": subscription_plan,
            "last_reset_daily": today_str,
            "last_reset_monthly": today_str,
            "is_suspended": False,
            "reports_count": 0,
            "image_count": 0
        }
        
        create_user(new_user)
        return jsonify({"message": "Registration successful"})
            
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@auth_bp.route('/api/profile/update', methods=['POST'])
@login_required
def update_profile():
    user_id = session.get('user_id')
    data = request.get_json()
    
    updates = {
        "name": data.get('name'),
        "company_name": data.get('company_name'),
        "phone": data.get('phone'),
        "location": data.get('location')
    }
    
    # Remove None values
    updates = {k: v for k, v in updates.items() if v is not None}
    
    try:
        update_user(user_id, updates)
        
        # Update session cache if needed
        if updates.get('name'):
            session['user'] = updates['name']
        
        return jsonify({"message": "Profile updated"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@auth_bp.route('/api/profile/password', methods=['POST'])
@login_required
def change_password():
    user_id = session.get('user_id')
    data = request.get_json()
    
    old_pass = data.get('old_password')
    new_pass = data.get('new_password')
    
    if not old_pass or not new_pass:
        return jsonify({"error": "Both fields required"}), 400
        
    if len(new_pass) < 8:
        return jsonify({"error": "New password too short"}), 400
        
    try:
        user = get_user_by_id(user_id)
        
        if not user or not verify_password(user.get("password_hash"), old_pass):
            return jsonify({"error": "Incorrect current password"}), 401
            
        new_hash = hash_password(new_pass)
        update_user(user_id, {"password_hash": new_hash})
        
        return jsonify({"message": "Password changed successfully"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@auth_bp.route('/api/me/details')
@login_required
def me_details():
    user_id = session.get('user_id')
    # Extra safety check (already handled by decorator but good practice)
    if not isinstance(user_id, str):
        return jsonify({"error": "Invalid session"}), 401
        
    user = get_user_by_id(user_id)
    if user:
        # Filter sensitive fields
        safe_user = {k: v for k, v in user.items() if k != "password_hash"}
        return jsonify(safe_user)
    return jsonify({"error": "User not found"}), 404

@auth_bp.route('/api/subscription/status')
@login_required
def subscription_status():
    user_id = session.get('user_id')
    user = get_user_by_id(user_id)
    
    if not user:
        return jsonify({"error": "User not found"}), 404

    # Default values logic
    plan = user.get("subscription_plan", "Basic")
    
    # Define limits based on plan
    LIMITS = {
        "Basic": {"reports": 3, "images_daily": 10},
        "Premium": {"reports": 10, "images_daily": 50},
        "Gold": {"reports": 30, "images_daily": float('inf')}
    }
    
    plan_limits = LIMITS.get(plan, LIMITS["Basic"])
    
    return jsonify({
        "plan": plan,
        "limits": plan_limits,
        "usage": {
            "reports": user.get("reports_count", 0),
            "images": user.get("image_count", 0)
        }
    })

@auth_bp.route('/logout')
def logout():
    session.clear()
    return redirect('/auth/login')