import os
import io
import base64
import json
import datetime
import hashlib
import time
from pathlib import Path
from typing import Dict, Any, List

from click import prompt
from flask import (
    Flask, request, jsonify, render_template,
    send_file, session, redirect, url_for
)
from flask_cors import CORS
from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv
from concurrent.futures import ThreadPoolExecutor
# ---------- LOCAL MODULES ----------
from auth import auth_bp, login_required
from admin import admin_bp
from google import genai
# database import removed
import prompts

# ---------- FIRESTORE SERVICES ----------
from services.firestore_audits import (
    list_audits,
    create_audit,
    get_audit_by_id
)

from services.firestore_audit_images import (
    add_audit_image,
    list_audit_images
)

from services.report_generator import generate_report_data
from services.image_renderer import render_finding_image

# ---------- ENV ----------
load_dotenv()

GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
if not GOOGLE_API_KEY:
    raise RuntimeError("GOOGLE_API_KEY not set")

client = genai.Client(api_key=GOOGLE_API_KEY)
# ---------- APP ----------
app = Flask(__name__, template_folder="template")
app.secret_key = os.getenv("SECRET_KEY", "dev-secret")
CORS(app)

app.register_blueprint(auth_bp, url_prefix="/auth")
app.register_blueprint(admin_bp, url_prefix="/admin")

# ---------- CONSTANTS ----------
ALLOWED_EXT = {"jpg", "jpeg", "png", "webp"}
UPLOAD_DIR = Path("static/uploads")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_IMAGE_DIM = 1024
JPEG_QUALITY = 75
MAX_WORKERS = 4


# =========================================================
# HELPERS
# =========================================================

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def pil_from_bytes(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data)).convert("RGB")


def img_to_b64(img: Image.Image) -> str:
    buff = io.BytesIO()
    img.save(buff, format="JPEG", quality=90)
    return base64.b64encode(buff.getvalue()).decode()


def draw_boxes(img: Image.Image, detections: List[Dict[str, Any]]) -> Image.Image:
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 16)
    except Exception:
        font = ImageFont.load_default()

    for d in detections:
        x1, y1, x2, y2 = d["box"]
        label = d["label"]
        draw.rectangle([x1, y1, x2, y2], outline="red", width=3)
        draw.text((x1 + 4, y1 + 4), label, fill="red", font=font)

    return img


# =========================================================
# GEMINI DETECTION
# =========================================================

def detect_from_bytes(raw: bytes) -> Dict[str, Any]:
    img = pil_from_bytes(raw)

    if max(img.size) > MAX_IMAGE_DIM:
        scale = MAX_IMAGE_DIM / max(img.size)
        img = img.resize(
            (int(img.width * scale), int(img.height * scale)),
            Image.Resampling.LANCZOS
        )

    prompt = prompts.auditor(img.width, img.height)

    try:
        print("🧠 Gemini attempt")
        print(f"📊 Image size: {img.width}x{img.height}")
        
        response = client.models.generate_content(
            model="models/gemini-2.5-flash",
            contents=[prompt, img])
        print("✅ Gemini response received")

    except Exception as e:
        print(f"❌ Gemini error: {type(e).__name__}: {str(e)}")
        app.logger.exception("Gemini API call failed")
        raise RuntimeError(f"Gemini API failed: {type(e).__name__} - {str(e)}")

    text = response.text or ""
    print(f"📝 Response text length: {len(text)}")

    if text.startswith("```"):
        text = text.split("```")[1].replace("json", "").strip()

    try:
        analysis = json.loads(text)
    except Exception as e:
        print(f"⚠️ JSON parse error: {e}")
        print(f"Raw response: {text[:500]}")
        return {
            "detections": [],
            "annotated_image_b64": img_to_b64(img),
            "wrong": [],
            "right": [],
            "todo": []
        }

    detections = []
    for w in analysis.get("wrong", []):
        if "box" in w:
            detections.append({
                "label": w.get("heading", "Hazard"),
                "box": w["box"]
            })

    annotated = draw_boxes(img.copy(), detections)

    return {
        "detections": detections,
        "annotated_image_b64": img_to_b64(annotated),
        "wrong": analysis.get("wrong", []),
        "right": analysis.get("right", []),
        "todo": analysis.get("todo", [])
    }

# =========================================================
# UI ROUTES
# =========================================================

# ================= STATIC PAGES =================

@app.route("/")
def landing():
    return render_template("landing.html")

@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html")


@app.route("/privacy-policy")
def privacy_policy_page():
    return render_template("privacy_policy.html")


@app.route("/terms-of-service")
def terms_of_service_page():
    return render_template("terms_of_service.html")


@app.route("/how-it-works")
def how_it_works_page():
    return render_template("how_it_works.html")


@app.route("/contact")
def contact_page():
    return render_template("contact.html")


@app.route("/meet-the-developers")
def meet_developers_page():
    return render_template("developers.html")

@app.route("/audits")
@login_required
def audits_page():
    return render_template("audits.html")

@app.route("/profile")
@login_required
def profile_page():
    return render_template("profile.html")

@app.route("/audits/new")
@login_required
def new_audit_page():
    return render_template("audit_create.html")


# =========================================================
# API — AUDITS
# =========================================================

@app.route("/api/audits", methods=["GET"])
@login_required
def api_list_audits():
    user_id = session["user_id"]
    return jsonify(list_audits(user_id))


@app.route("/api/audits", methods=["POST"])
@login_required
def api_create_audit():
    user_id = session["user_id"]
    data = request.form

    audit_id = create_audit(
        user_id=user_id,
        site_name=data.get("site_name"),
        location=data.get("location"),
        audit_date=data.get("audit_date")
    )

    images = request.files.getlist("images")
    if images:
        process_audit_images(audit_id, images)

    return jsonify({"id": audit_id, "message": "Audit created"})


@app.route("/quick-report")
@login_required
def quick_report_page():
    return render_template("quick_report.html")


@app.route("/api/quick-report", methods=["POST"])
@login_required
def api_quick_report():
    user_id = session["user_id"]
    data = request.form

    # 1. Create Audit
    audit_id = create_audit(
        user_id=user_id,
        site_name=data.get("site_name"),
        location=data.get("location"),
        audit_date=data.get("audit_date")
    )

    # 2. Process Images
    images = request.files.getlist("images")
    if images:
        # This will hold the request until all images are processed
        process_audit_images(audit_id, images)
    
    # 3. Mark as CLOSED (Optional, but fits "Report" concept)
    # form import might be needed if not top-level, checking imports...
    from services.firestore_audits import update_audit
    update_audit(audit_id, {"status": "CLOSED"})

    # 4. Return ID for redirect
    return jsonify({"id": audit_id, "message": "Report generated"})


@app.route("/api/audits/<audit_id>", methods=["GET"])
@login_required
def api_get_audit(audit_id):
    audit = get_audit_by_id(audit_id)

    if not audit:
        return jsonify({"error": "Audit not found"}), 404

    if audit["user_id"] != session["user_id"]:
        return jsonify({"error": "Unauthorized"}), 403

    audit["images"] = list_audit_images(audit_id)
    return jsonify(audit)


@app.route("/report")
@login_required
def report_latest():
    user_id = session["user_id"]
    audits = list_audits(user_id)
    
    if not audits:
        return redirect(url_for('new_audit_page'))
    
    # Defaults to latest (first in list)
    latest_audit = audits[0]
    audit_id = latest_audit["id"]
    
    report_data = generate_report_data(audit_id)
    if not report_data:
        return "Error generating report", 500
        
    return render_template("report.html", data=report_data)


@app.route("/audits/<audit_id>")
@login_required
def view_audit_dashboard(audit_id):
    audit = get_audit_by_id(audit_id)
    if not audit:
        return "Not Found", 404
        
    if audit["user_id"] != session["user_id"]:
        return "Unauthorized", 403
        
    images = list_audit_images(audit_id)
    
    # Calculate stats for the dashboard
    hazards = 0
    good = 0
    for img in images:
        hazards += len(img.get("analysis", {}).get("wrong", []))
        good += len(img.get("analysis", {}).get("right", []))
        
    # Format date for display (Month Year)
    display_date = audit.get("audit_date", "")
    try:
        if display_date:
            d = datetime.datetime.strptime(display_date, "%Y-%m-%d")
            display_date = d.strftime("%B %Y")
    except:
        pass
        
    return render_template("audit_dashboard.html", audit=audit, images=images, stats={"hazards": hazards, "good": good}, display_date=display_date)


@app.route("/api/audits/<audit_id>/images", methods=["POST"])
@login_required
def api_add_audit_images(audit_id):
    audit = get_audit_by_id(audit_id)
    if not audit or audit["user_id"] != session["user_id"]:
        return jsonify({"error": "Unauthorized"}), 403
        
    if audit.get("status") == "CLOSED":
        return jsonify({"error": "Audit is closed"}), 400
        
    images = request.files.getlist("images")
    if images:
        process_audit_images(audit_id, images)
        
    return jsonify({"success": True})


@app.route("/api/audits/<audit_id>/close", methods=["POST"])
@login_required
def api_close_audit(audit_id):
    from services.firestore_audits import update_audit
    
    audit = get_audit_by_id(audit_id)
    if not audit or audit["user_id"] != session["user_id"]:
        return jsonify({"error": "Unauthorized"}), 403
        
    update_audit(audit_id, {"status": "CLOSED"})
    
    # Optional: Generate and cache report immediately?
    # For now, next /report call will cache it.
    
    return jsonify({"success": True})


@app.route("/audits/<audit_id>/report")
@login_required
def view_audit_report(audit_id):
    report_data = generate_report_data(audit_id)
    if not report_data:
        return "Audit not found", 404
        
    # Check permissions
    if report_data["audit"]["user_id"] != session["user_id"]:
        return "Unauthorized", 403

    return render_template("report.html", data=report_data)

    return render_template("report.html", data=report_data)


@app.route("/api/render_finding/<audit_id>/<string:image_id>/<int:finding_index>")
def render_finding_route(audit_id, image_id, finding_index):
    """
    Dynamically renders an image with ONLY the specific hazard box drawn.
    """
    # Security: check if user can view this audit
    # (Simplified for now - strictly should fetch audit & check user_id)
    
    # 1. Get Image Data
    images = list_audit_images(audit_id)
    target_img = next((img for img in images if img["id"] == image_id), None)
    
    if not target_img:
        return "Image not found", 404
        
    # 2. Get specific finding
    analysis = target_img.get("analysis", {})
    wrongs = analysis.get("wrong", [])
    
    if finding_index < 0 or finding_index >= len(wrongs):
        return "Finding index out of range", 404
        
    finding = wrongs[finding_index]
    box = finding.get("box")
    
    if not box:
        # Fallback: serve original if no box
        return send_file(target_img["image_path"], mimetype='image/jpeg')
        
    # 3. Render
    img_bytes = render_finding_image(target_img["image_path"], box)
    
    if not img_bytes:
        return "Error rendering image", 500
        
    return send_file(
        io.BytesIO(img_bytes),
        mimetype='image/jpeg',
        as_attachment=False,
        download_name=f"finding_{image_id}_{finding_index}.jpg"
    )

# =========================================================
# IMAGE PROCESSING (PHASE 2A)
# =========================================================

def process_audit_images(audit_id: str, files):
    for f in files:
        if not allowed_file(f.filename):
            continue

        raw = f.read()

        # Save original
        name = f"{audit_id}_{int(time.time()*1000)}_{hashlib.md5(f.filename.encode()).hexdigest()[:6]}.jpg"
        path = UPLOAD_DIR / name
        with open(path, "wb") as out:
            out.write(raw)

        try:
            result = detect_from_bytes(raw)
        except Exception as e:
            app.logger.exception("Detection failed")
            continue   # skip this image, don't crash whole audit


        ann_path = ""
        if result.get("annotated_image_b64"):
            ann_bytes = base64.b64decode(result["annotated_image_b64"])
            ann_name = f"ann_{name}"
            ann_path = UPLOAD_DIR / ann_name
            with open(ann_path, "wb") as f:
                f.write(ann_bytes)

        add_audit_image(
            audit_id=audit_id,
            image_data={
                "image_path": str(path),
                "annotated_path": str(ann_path),
                "created_at": datetime.datetime.utcnow().isoformat(),
                "analysis": result  # Pass full analysis result (wrong, right, todo)
            }
        )


# =========================================================
# API — DETECT
# =========================================================

@app.route('/how_it_works.html')
def how_it_works():
    return render_template('how_it_works.html')

@app.route('/profile')
@login_required
def profile():
    return render_template('profile.html')

@app.route('/privacy_policy.html')
def privacy_policy():
    return render_template('privacy_policy.html')

@app.route('/terms_of_service.html')
def terms_of_service():
    return render_template('terms_of_service.html')

@app.route('/contact.html')
def contact():
    return render_template('contact.html')

@app.route('/developers.html')
def developers():
    return render_template('developers.html')

@app.route('/subscription')
def subscription():
    return render_template('subscription.html')

@app.route("/api/demo/detect", methods=["POST"])
def demo_detect():
    """Public demo endpoint (no login required)"""
    if "image" not in request.files:
        return jsonify({"error": "No image"}), 400

    f = request.files["image"]
    if not allowed_file(f.filename):
        return jsonify({"error": "Invalid file"}), 400
        
    
    if session.get("demo_used"):
         return jsonify({"error": "Demo limit reached. Please sign up for more."}), 403

    try:
        result = detect_from_bytes(f.read())
        session["demo_used"] = True
        return jsonify(result)
    except Exception as e:
        print("Demo Error:", e)
        return jsonify({"error": "Analysis failed. Please try again."}), 500

@app.route("/detect", methods=["POST"])
@login_required
def detect():
    if "image" not in request.files:
        return jsonify({"error": "No image"}), 400

    f = request.files["image"]
    if not allowed_file(f.filename):
        return jsonify({"error": "Invalid file"}), 400

    try:
        return jsonify(detect_from_bytes(f.read()))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# =========================================================
# RUN
# =========================================================

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)