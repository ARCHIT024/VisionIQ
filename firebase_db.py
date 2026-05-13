from firebase_init import db
from google.cloud.firestore import SERVER_TIMESTAMP, Query
import datetime

# ---------- USERS ----------

def create_user(user_data: dict) -> str:
    """
    Creates a new user in the 'users' collection.
    Returns the document ID.
    """
    # Check if email exists first (optional, but good for unique constraint simulation)
    # real unique constraint should be handled by checking before calling this or using email as doc ID
    # Here we use auto-generated ID but query by email
    
    # Add timestamps
    user_data["created_at"] = SERVER_TIMESTAMP
    
    ref = db.collection("users").add(user_data)
    return ref[1].id

def get_user_by_email(email: str) -> dict:
    """
    Finds a user by email. Returns dict with 'id' or None.
    """
    users_ref = db.collection("users")
    query = users_ref.where("email", "==", email).limit(1).stream()
    
    for doc in query:
        user = doc.to_dict()
        user["id"] = doc.id
        return user
    return None

def get_user_by_id(user_id: str) -> dict:
    """
    Get user by doc ID.
    """
    doc_ref = db.collection("users").document(user_id)
    doc = doc_ref.get()
    if doc.exists:
        user = doc.to_dict()
        user["id"] = doc.id
        return user
    return None

def update_user(user_id: str, updates: dict):
    """
    Update user fields.
    """
    db.collection("users").document(user_id).update(updates)

# ---------- AUDITS ----------

def create_audit(user_id: str, site_name: str, location: str, audit_date: str) -> str:
    """
    Create a new audit document.
    """
    audit_data = {
        "user_id": user_id,
        "site_name": site_name,
        "location": location,
        "audit_date": audit_date,
        "created_at": SERVER_TIMESTAMP
    }
    ref = db.collection("audits").add(audit_data)
    return ref[1].id

def list_audits(user_id: str) -> list:
    """
    List audits for a specific user.
    """
    audits_ref = db.collection("audits")
    query = audits_ref.where("user_id", "==", user_id).order_by("created_at", direction=Query.DESCENDING).stream()
    
    audits = []
    for doc in query:
        a = doc.to_dict()
        a["id"] = doc.id
        # Convert timestamps to iso strings if needed, or let frontend handle
        if a.get("created_at"):
            a["created_at"] = a["created_at"].isoformat() if hasattr(a["created_at"], "isoformat") else str(a["created_at"])
        audits.append(a)
    return audits

def get_audit_by_id(audit_id: str) -> dict:
    doc_ref = db.collection("audits").document(audit_id)
    doc = doc_ref.get()
    if doc.exists:
        a = doc.to_dict()
        a["id"] = doc.id
        return a
    return None

# ---------- AUDIT IMAGES ----------

def add_audit_image(audit_id: str, image_data: dict) -> str:
    """
    Adds an image under:
    audits/{audit_id}/images/{image_id}
    """
    ref = (
        db.collection("audits")
        .document(audit_id)
        .collection("images")
        .add({
            **image_data,
            "created_at": SERVER_TIMESTAMP
        })
    )
    return ref[1].id


def get_audit_images(audit_id: str) -> list:
    """
    Fetch all images for an audit
    """
    docs = (
        db.collection("audits")
        .document(audit_id)
        .collection("images")
        .order_by("created_at")
        .stream()
    )

    images = []
    for d in docs:
        img = d.to_dict()
        img["id"] = d.id
        images.append(img)

    return images
