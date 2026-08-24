"""
Chaudhary Poultry Services - WhatsApp Invoice Agent
Final Version: weight*rate entry + auto vehicle + permission se send
"""

import os
import sqlite3
import requests
from datetime import datetime
from flask import Flask, request
from PIL import Image, ImageDraw, ImageFont

# ================== CONFIG ==================
TOKEN = os.getenv("WHATSAPP_TOKEN", "YOUR_TOKEN_HERE")
PHONE_ID = os.getenv("PHONE_NUMBER_ID", "YOUR_PHONE_ID")
VERIFY_TOKEN = "chaudhary123"
API = f"https://graph.facebook.com/v18.0/{PHONE_ID}"

app = Flask(__name__)
DB = "cps.db"

# pending[owner_number] = {"party":..., "party_phone":..., "entries":[...], "invoice_path":...}
pending = {}

# ================== DATABASE ==================
def init_db():
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS parties (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE,
        phone TEXT,
        created_at TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS vehicles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        party_id INTEGER,
        vehicle TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        inv_no INTEGER,
        party TEXT,
        vehicle TEXT,
        weight REAL,
        rate REAL,
        total REAL,
        date TEXT)""")
    c.commit()
    return c

conn = init_db()

def save_party(name, phone, vehicles):
    try:
        cur = conn.execute("INSERT INTO parties (name, phone, created_at) VALUES (?,?,?)",
                           (name, phone, datetime.now().strftime("%d-%m-%Y")))
        pid = cur.lastrowid
        for v in vehicles:
            conn.execute("INSERT INTO vehicles (party_id, vehicle) VALUES (?,?)", (pid, v))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False

def get_party(name):
    r = conn.execute("SELECT id, name, phone FROM parties WHERE name=?", (name,))
    return r.fetchone()

def get_vehicles(party_id):
    return [row[0] for row in conn.execute(
        "SELECT vehicle FROM vehicles WHERE party_id=?", (party_id,)).fetchall()]

def next_inv_no():
    return (conn.execute("SELECT MAX(inv_no) FROM invoices").fetchone()[0] or 0) + 1

def save_invoice(inv_no, party, vehicle, w, r, total):
    conn.execute("INSERT INTO invoices VALUES (NULL,?,?,?,?,?,?,?)",
                 (inv_no, party, vehicle, w, r, total,
                  datetime.now().strftime("%d-%b-%Y")))
    conn.commit()

# ================== INVOICE IMAGE ==================
def font(size, bold=True):
    for p in (["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"]):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()

def make_invoice(inv_no, party, entries):
    n = len(entries)
    W = 900
    H = 400 + n * 110
    img = Image.new("RGB", (W, H), "#ffffff")
    d = ImageDraw.Draw(img)
    GREEN = (21, 87, 36)

    # Header
    d.rectangle([0, 0, W, 100], fill=GREEN)
    d.text((W//2, 50), "Chaudhary Poultry Service",
           font=font(36), fill="white", anchor="mm")

    # Date & Party
    d.text((80, 130), f"Date:", font=font(24), fill="#555555")
    d.text((280, 130), datetime.now().strftime("%d-%b-%Y"), font=font(24))
    d.text((80, 170), f"Party:", font=font(24), fill="#555555")
    d.text((280, 170), party, font=font(24, bold=True))

    # Entries
    y = 230
    tw, gt = 0, 0
    for i, (v, w, r) in enumerate(entries, 1):
        amt = w * r
        tw += w
        gt += amt
        d.text((80, y), f"VEHICLE: {v}",
               font=font(22, bold=True), fill=GREEN)
        d.text((80, y+40), f"{i}. {w:g} kg * {r:g} = Rs. {amt:,.0f}",
               font=font(26))
        y += 110

    # Totals box
    ty = y + 10
    d.rounded_rectangle([60, ty, W-60, ty+130], radius=12,
                        outline=GREEN, width=3)
    d.text((90, ty+30), f"TOTAL WEIGHT:",
           font=font(24, bold=True), fill="#333333", anchor="lm")
    d.text((W-90, ty+30), f"{tw:,.0f} kg",
           font=font(24, bold=True), fill="#333333", anchor="rm")
    d.text((90, ty+95), f"GRAND TOTAL:",
           font=font(28, bold=True), fill=GREEN, anchor="lm")
    d.text((W-90, ty+95), f"Rs. {gt:,.0f}",
           font=font(30, bold=True), fill=GREEN, anchor="rm")

    path = f"invoices/invoice_CPS-{inv_no:04d}.png"
    img.save(path)
    return path

# ================== WHATSAPP SEND ==================
def send_text(to, body):
    if not to:
        return
    requests.post(f"{API}/messages",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"messaging_product": "whatsapp", "to": to.replace("+", ""),
              "type": "text", "text": {"body": body}})

def send_image(to, path):
    with open(path, "rb") as f:
        up = requests.post(f"{API}/media",
            headers={"Authorization": f"Bearer {TOKEN}"},
            files={"file": (os.path.basename(path), f, "image/png"),
                   "type": (None, "image/png"),
                   "messaging_product": (None, "whatsapp")})
    mid = up.json().get("id")
    requests.post(f"{API}/messages",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"messaging_product": "whatsapp", "to": to.replace("+", ""),
              "type": "image",
              "image": {"id": mid, "caption": "Chaudhary Poultry Service"}})

# ================== WEBHOOK ==================
@app.route("/webhook", methods=["GET"])
def verify():
    if request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge")
    return "Forbidden", 403

@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json(silent=True) or {}
    try:
        msg = data["entry"][0]["changes"][0]["value"]["messages"][0]
        sender = msg["from"]
        text = msg.get("text", {}).get("body", "").strip()
    except (KeyError, IndexError):
        return "OK"

    low = text.lower()
    state = pending.get(sender)

    # ---------- 1. Naya Party ----------
    # Format: new Malik 923001234567 250 65
    if low.startswith(("new ", "naya ")):
        parts = text.split()[1:]
        if len(parts) < 3:
            send_text(sender,
                "Format:\n"
                "*new Naam PartyNo Vehicle1 Vehicle2...*\n\n"
                "Misal:\n*new Malik 923001234567 250 65*")
            return "OK"

        name = parts[0].title()
        phone = parts[1]
        vehicles = [v.upper() for v in parts[2:]]

        if save_party(name, phone, vehicles):
            pending[sender] = {"party": name, "party_phone": phone,
                               "entries": [], "invoice_path": None}
            send_text(sender,
                f"*Party Saved!*\n\n"
                f"Party: {name}\n"
                f"Number: {phone}\n"
                f"Vehicles: {', '.join(vehicles)}\n\n"
                f"Ab bhejein: *weight*rate*\n"
                f"Misal: *666*250*\n\n"
                f"Invoice banane ke liye: *done*")
        else:
            send_text(sender, f"Party '{name}' pehle se registered hai!")

    # ---------- 2. done: Preview + Permission ----------
    elif low == "done":
        if not state or not state["entries"]:
            send_text(sender, "Koi entry nahi hai! Pehle *weight*rate* bhejein.")
            return "OK"

        inv_no = next_inv_no()
        for v, w, r in state["entries"]:
            save_invoice(inv_no, state["party"], v, w, r, w*r)
        state["invoice_path"] = make_invoice(inv_no, state["party"], state["entries"])

        tw = sum(w for _, w, _ in state["entries"])
        gt = sum(w*r for _, w, r in state["entries"])
        lines = [f"*CHAUDHARY POULTRY SERVICE*",
                 f"Date: {datetime.now().strftime('%d-%b-%Y')}",
                 f"Party: {state['party']}\n"]
        for i, (v, w, r) in enumerate(state["entries"], 1):
            lines.append(f"*VEHICLE: {v}*")
            lines.append(f"{i}. {w:g} kg * {r:g} = Rs. {w*r:,.0f}\n")
        lines.append(f"TOTAL WEIGHT: {tw:,.0f} kg")
        lines.append(f"GRAND TOTAL: Rs. {gt:,.0f}")
        lines.append("\n-------------------")
        lines.append(f"Ye invoice *{state['party']}* ({state['party_phone']}) ko bhejni hai?")
        lines.append("*yes* = Send | *no* = Cancel")

        send_image(sender, state["invoice_path"])
        send_text(sender, "\n".join(lines))

    # ---------- 3. yes/no Permission ----------
    elif low in ("yes", "haan", "send"):
        if not state or not state["invoice_path"]:
            send_text(sender, "Pehle *done* likh kar invoice banayein.")
            return "OK"
        party_phone = state["party_phone"]
        party_name = state["party"]
        send_text(party_phone,
                  f"Assalam-o-Alaikum {party_name}!\nAapki invoice Chaudhary Poultry Service se:")
        send_image(party_phone, state["invoice_path"])
        send_text(sender, f"Invoice *{party_name}* ({party_phone}) ko bhej di gayi!")
        del pending[sender]

    elif low in ("no", "nahi", "cancel"):
        if sender in pending:
            del pending[sender]
        send_text(sender, "Cancel ho gaya.")

    # ---------- 4. Entry: weight*rate ----------
    # Misal: 666*250
    elif state and "*" in text and len(text.split()) == 1:
        try:
            w_str, r_str = text.split("*")
            w, r = float(w_str.strip()), float(r_str.strip())
            if w <= 0 or r <= 0:
                raise ValueError
        except ValueError:
            send_text(sender, "Format: *weight*rate*\nMisal: *666*250*")
            return "OK"

        # Auto vehicle pick - pehli unused vehicle
        used = {e[0] for e in state["entries"]}
        all_v = get_vehicles(get_party(state["party"])[0])
        remaining = [v for v in all_v if v not in used]

        if not remaining:
            send_text(sender,
                "Saari vehicles use ho chuki hain!\n"
                "Invoice ke liye: *done*")
            return "OK"

        vehicle = remaining[0]
        amt = w * r
        state["entries"].append((vehicle, w, r))
        balance = sum(e[1]*e[2] for e in state["entries"])

        send_text(sender,
            f"Entry #{len(state['entries'])} added!\n\n"
            f"Vehicle: *{vehicle}* (auto)\n"
            f"{w:g} x {r:g} = Rs. {amt:,.0f}\n"
            f"Balance: Rs. {balance:,.0f}\n\n"
            f"Agli entry bhejein ya *done*")

    # ---------- Help ----------
    else:
        send_text(sender,
            "*CHAUDHARY POULTRY SERVICE*\n\n"
            "*Commands:*\n\n"
            "1. Naya party:\n"
            "new Naam PartyNo Vehicle1 Vehicle2...\n"
            "Misal: new Malik 923001234567 250 65\n\n"
            "2. Entry:\n"
            "weight*rate\n"
            "Misal: 666*250\n\n"
            "3. Invoice:\ndone\n\n"
            "4. Send karna:\nyes / no")
    return "OK"

if __name__ == "__main__":
    os.makedirs("invoices", exist_ok=True)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
