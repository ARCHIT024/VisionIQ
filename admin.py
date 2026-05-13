from flask import Blueprint, render_template, jsonify, request, session
from firebase_init import db
from auth import admin_required
from google.cloud.firestore import Query

admin_bp = Blueprint('admin', __name__)

@admin_bp.route('/')
@admin_required
def dashboard():
    return render_template('admin_dashboard.html')

@admin_bp.route('/api/stats')
@admin_required
def get_stats():
    # Firestore counts need aggregation queries or simple client-side count for small apps
    # For efficiency in small scale, we can just get count() using aggregation query if available or list
    
    # User Count
    users_coll = db.collection("users")
    user_count = users_coll.count().get()[0][0].value
    
    # Active Users
    active_user_count = users_coll.where("is_suspended", "==", False).count().get()[0][0].value
    
    # Audit Count
    audit_count = db.collection("audits").count().get()[0][0].value
    
    # Bugs
    open_bug_count = db.collection("bugs").where("status", "==", "open").count().get()[0][0].value
    
    return jsonify({
        "user_count": user_count,
        "active_user_count": active_user_count,
        "audit_count": audit_count,
        "open_bug_count": open_bug_count
    })

@admin_bp.route('/api/users')
@admin_required
def list_users():
    docs = db.collection("users").order_by("created_at", direction=Query.DESCENDING).stream()
    users = []
    for doc in docs:
        u = doc.to_dict()
        u["id"] = doc.id
        # sanitize timestamps
        if u.get("created_at"):
             u["created_at"] = str(u["created_at"])
        users.append(u)
    return jsonify(users)

@admin_bp.route('/api/users/<user_id>/suspend', methods=['POST'])
@admin_required
def suspend_user(user_id):
    doc_ref = db.collection("users").document(user_id)
    doc = doc_ref.get()
    
    if not doc.exists:
        return jsonify({"error": "User not found"}), 404
        
    user_data = doc.to_dict()
    current_status = user_data.get("is_suspended", False)
    new_status = not current_status
    
    doc_ref.update({"is_suspended": new_status})
    
    action = "suspended" if new_status else "unsuspended"
    return jsonify({"message": f"User {action}", "is_suspended": new_status})

@admin_bp.route('/api/bugs')
@admin_required
def list_bugs():
    # Join logic is hard in NoSQL. For now just list bugs.
    # Ideally bugs document should store reporter name/email snapshot.
    docs = db.collection("bugs").order_by("created_at", direction=Query.DESCENDING).stream()
    bugs = []
    for doc in docs:
        b = doc.to_dict()
        b["id"] = doc.id
        
        # Fetch user info if missing (N+1 problem, but okay for admins right now)
        if b.get("user_id") and not b.get("reported_by"):
             u_doc = db.collection("users").document(b["user_id"]).get()
             if u_doc.exists:
                 u = u_doc.to_dict()
                 b["reported_by"] = u.get("name")
                 b["email"] = u.get("email")
                 
        if b.get("created_at"):
             b["created_at"] = str(b["created_at"])
             
        bugs.append(b)
    return jsonify(bugs)

@admin_bp.route('/api/bugs/<bug_id>/status', methods=['POST'])
@admin_required
def update_bug_status(bug_id):
    status = request.json.get('status')
    if status not in ['open', 'closed', 'in_progress']:
        return jsonify({"error": "Invalid status"}), 400
        
    db.collection("bugs").document(bug_id).update({"status": status})
    return jsonify({"message": "Bug status updated"})
