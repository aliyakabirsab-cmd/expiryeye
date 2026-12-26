"""ExpiryEye web app. Run: python expiryeye_web.py  then open http://localhost:8000
Photo scanning: pip install pytesseract pillow  (+ install Tesseract OCR)"""
import calendar, io, json, os, re, secrets, threading
from datetime import date
from email import policy
from email.parser import BytesParser
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

FOLDER = os.path.dirname(os.path.abspath(__file__))
user = threading.local()          # each browser gets its own data file
lock = threading.Lock()
STATES = ("All", "Expired", "Expiring soon", "Safe")


# ---------- data ----------
def data_file():
    return os.path.join(FOLDER, f"expiryeye_{user.id}.json")

def load():
    data = {"items": [], "log": [], "days": 7, "remind": True, "next": 1}
    if os.path.exists(data_file()):
        with open(data_file()) as f:
            data.update(json.load(f))
    return data

def save(data):
    with open(data_file(), "w") as f:
        json.dump(data, f, indent=2)

def days_left(p):
    return (date.fromisoformat(p["expiry"]) - date.today()).days

def status(p, data):
    n = days_left(p)
    return "Expired" if n < 0 else "Expiring soon" if n <= data["days"] else "Safe"

def nice(iso):
    return date.fromisoformat(iso).strftime("%d %b %Y")

def when(p):
    n = days_left(p)
    if n == 0:
        return "Expires today"
    word = "day" if abs(n) == 1 else "days"
    return f"Expires in {n} {word}" if n > 0 else f"Expired {-n} {word} ago"

def use_order(items):
    """Products to use, most urgent first. Expired ones are left out."""
    return sorted((p for p in items if days_left(p) >= 0), key=lambda p: (p["expiry"], p["id"]))


# ---------- page pieces ----------
def card(body, extra=""):
    return f'<div class="card {extra}">{body}</div>'

def button(action, label, style="", ask="", **hidden):
    fields = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in hidden.items())
    confirm = f' onsubmit="return confirm(\'{ask}\')"' if ask else ""
    return f'<form method="post" action="/{action}" class="in"{confirm}>{fields}<button class="{style}">{label}</button></form>'

def item(p, data, actions=False, first=False):
    s = status(p, data)
    badge = f'<span class="badge {s.split()[0]}">{s}</span>'
    if first:
        badge = '<span class="badge use">Use first</span> ' + badge
    batch = f" &middot; Batch {escape(p['batch'])}" if p.get("batch") else ""
    body = (f"<div>{badge}</div><b>{escape(p['name'])}</b>{batch}<br>"
            f"<small>{escape(p['cat'] or 'Other products')} &middot; {nice(p['expiry'])}</small><br>"
            f"{when(p)}<br><small>Left: <b>{p['qty']}</b> / {p.get('total', p['qty'])}</small>")
    if actions:
        i = p["id"]
        body += (f"<br><a class='btn light' href='/edit?id={i}'>&#9998; Edit</a> "
                 f"<a class='btn light' href='/add?{escape(urlencode({'name': p['name'], 'cat': p['cat']}))}'>&#8801;+ Add batch</a> ")
        if s == "Expired":
            body += button("done", "Wasted", "red", "Mark as wasted?", id=i, type="Wasted")
        else:
            body += button("done", "&#10003; Consumed", id=i, type="Consumed")
    return card(body, "first" if first else "")

def product_form(action, values, label, hidden=""):
    v = lambda key: escape(str(values.get(key, "")))
    return (f"<form method='post' action='/{action}' class='card'>{hidden}"
            f"<label>Product name<input name='name' value='{v('name')}' required></label>"
            f"<label>Category<input name='cat' value='{v('cat')}' placeholder='Food, Medicine, Cosmetics...'></label>"
            f"<label>Batch number (optional)<input name='batch' value='{v('batch')}'></label>"
            f"<label>Quantity<input name='qty' type='number' min='1' value='{v('qty') or 1}' required></label>"
            f"<label>Expiry date<input name='expiry' type='date' value='{v('expiry')}' required></label>"
            f"<button class='wide'>{label}</button></form>")


# ---------- pages ----------
def home(data, q):
    states = [status(p, data) for p in data["items"]]
    cards = card(f"<h2>{len(states)}</h2>Total products")
    cards += "".join(card(f"<h2 class='{s.split()[0]}-text'>{states.count(s)}</h2>{s}") for s in STATES[1:])
    due = sorted((p for p in data["items"] if status(p, data) != "Safe"), key=lambda p: p["expiry"])
    alert = ""
    if due and data["remind"]:
        text = ", ".join(f"{p['name']} ({when(p).lower()})" for p in due)
        alert = card(f"&#128276; <b>Reminder:</b> <span id='due'>{escape(text)}</span>", "warn")
    order = use_order(data["items"])
    if order:
        p = order[0]
        top = card(f"<small>USE THIS PRODUCT FIRST</small><h2>{escape(p['name'])}</h2>{when(p)} &middot; {nice(p['expiry'])}", "first")
        rest = "".join(item(p, data) for p in order[1:3])
    else:
        top, rest = card("Nothing to use yet. Add a product."), ""
    return (f"<small>Welcome back &#128075;</small><h1>Expiry Overview</h1>{alert}{top}<div class='grid'>{cards}</div>"
            "<a class='btn' href='/add'>+ Add product</a> <a class='btn light' href='/scan'>Scan products</a>"
            + (f"<h3>Next in line <a href='/inventory'>See all</a></h3>{rest}" if rest else ""))

def inventory(data, q):
    search, state, cat = q.get("q", ""), q.get("state", "All"), q.get("cat", "")
    cats = sorted({p["cat"] for p in data["items"] if p["cat"]})
    chips = "".join(f"<a class='chip {'on' if s == state else ''}' href='/inventory?{escape(urlencode({'q': search, 'state': s, 'cat': cat}))}'>{s}</a>"
                    for s in STATES)
    options = "<option value=''>All categories</option>" + "".join(
        f"<option {'selected' if c == cat else ''}>{escape(c)}</option>" for c in cats)
    rows = sorted(data["items"], key=lambda p: (p["expiry"], p["id"]))
    rows = [p for p in rows if search.lower() in p["name"].lower()
            and state in ("All", status(p, data)) and cat in ("", p["cat"])]
    groups = {}
    for p in rows:
        groups.setdefault(p["name"].lower(), []).append(p)
    order = use_order(data["items"])
    first_id = order[0]["id"] if order else None
    out = ""
    for batches in groups.values():
        left = sum(p["qty"] for p in batches)
        word = "batch" if len(batches) == 1 else "batches"
        out += f"<h3>{escape(batches[0]['name'])} <small>{len(batches)} {word} &middot; {left} left</small></h3>"
        out += "".join(item(p, data, True, p["id"] == first_id) for p in batches)
    return ("<h1>My Inventory</h1><a class='btn' href='/add'>+ Add</a>"
            f"<form><input type='hidden' name='state' value='{escape(state)}'>"
            f"<input name='q' placeholder='Search by name...' value='{escape(search)}'>"
            f"<select name='cat' onchange='this.form.submit()'>{options}</select><button>Search</button></form>"
            f"<div>{chips}</div>" + (out or card("No products to show")))

def add_page(data, q):
    return "<h1>Add product</h1>" + product_form("add", q, "Save product")

def edit_page(data, q):
    p = next((p for p in data["items"] if str(p["id"]) == q.get("id")), None)
    if not p:
        return card("Product not found")
    hidden = f"<input type='hidden' name='id' value='{p['id']}'>"
    return ("<h1>Edit product</h1>" + product_form("edit", p, "Save changes", hidden)
            + button("delete", "Delete this product", "red", "Delete this product?", id=p["id"]))

def scan_page(data, q):
    modes = (("first", "Find use-first product", "Line up 2 or more products with the expiry labels facing the camera."),
             ("one", "Scan one date", "Take a close, clear photo of one expiry date."))
    return "<h1>Scan Products</h1>" + "".join(
        card(f"<b>&#128247; {title}</b><p>{help_}</p><form method='post' action='/scan' enctype='multipart/form-data'>"
             f"<input type='hidden' name='mode' value='{mode}'>"
             "<input type='file' name='photo' accept='image/*' required><button class='wide'>Scan</button></form>")
        for mode, title, help_ in modes)

def history(data, q):
    return "<h1>History</h1><p>Every item you used up or threw away.</p>" + ("".join(
        card(f"<b>{escape(x['name'])}</b> x {x['qty']}<br>{x['type']} &middot; {nice(x['date'])}")
        for x in reversed(data["log"])) or card("Nothing here yet."))

def reports(data, q):
    total, months = {"Consumed": 0, "Wasted": 0}, {}
    for x in data["log"]:
        total[x["type"]] += x["qty"]
        months.setdefault(x["date"][:7], {"Consumed": 0, "Wasted": 0})[x["type"]] += x["qty"]
    u, w = total["Consumed"], total["Wasted"]
    rate = round(100 * u / (u + w)) if u + w else 0
    boxes = "".join(card(f"<h2>{n}</h2><small>{t}</small>") for n, t in ((u, "Items used"), (w, "Items wasted"), (f"{rate}%", "Used in time")))
    rows = "".join(f"<p>{m}: used {v['Consumed']}, wasted {v['Wasted']}</p>" for m, v in sorted(months.items()))
    return f"<h1>Reports</h1><div class='grid three'>{boxes}</div>" + card("<b>Monthly summary</b>" + (rows or "<p>No activity yet.</p>"))

def settings(data, q):
    allow = ("<p>Allow browser notifications for reminders. "
             "<button type='button' class='light' onclick=\"window.Notification?Notification.requestPermission().then(r=>alert('Notifications: '+r)):alert('Not supported in this browser')\">Allow</button><br>"
             "<small>Reminders appear only while the app is open.</small></p>")
    return ("<h1>Settings</h1><form method='post' action='/settings' class='card'>"
            f"<label>\"Expiring soon\" means within (days)<input name='days' type='number' min='1' value='{data['days']}' required></label>"
            f"<label class='row'>Show reminder notifications<input class='switch' type='checkbox' name='remind' {'checked' if data['remind'] else ''}></label>"
            f"{allow}<button class='wide'>Save settings</button></form>"
            + card("<b>&#128241; Your data</b><p>Saved separately for this browser. No account is needed. "
                   "It is not synced to other phones, and clearing browser data will lose access to it.</p>"
                   + button("erase", "Erase all data", "red", "Erase everything?")))

PAGES = {"/": home, "/inventory": inventory, "/add": add_page, "/edit": edit_page,
         "/scan": scan_page, "/history": history, "/reports": reports, "/settings": settings}

CSS = """*{box-sizing:border-box}body{font-family:system-ui,sans-serif;background:#f4faf5;color:#10261a;max-width:480px;margin:auto;padding:0 14px 90px}
header{display:flex;justify-content:space-between;align-items:center;padding:12px 0;font-size:20px;font-weight:bold}
header a{text-decoration:none;color:#10261a}.logo{background:#16a34a;color:#fff;border-radius:10px;padding:4px 8px}.green{color:#16a34a}
h1{font-size:24px;margin:8px 0}h2{margin:4px 0}
.card{display:block;background:#fff;border:1px solid #dcebdf;border-radius:16px;padding:14px;margin:8px 0;overflow-wrap:anywhere}
.first{border:2px solid #c62828}.warn{background:#fff6e6;border-color:#f0c778}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}.grid .card{margin:0}.three{grid-template-columns:1fr 1fr 1fr}
input,select{width:100%;padding:11px;margin:4px 0 8px;border:1px solid #cfe0d3;border-radius:10px;font-size:16px}
button,.btn{background:#16a34a;color:#fff;border:1px solid #16a34a;border-radius:10px;padding:9px 12px;margin:3px 0;font-size:14px;display:inline-block;text-decoration:none}
.light{background:#fff;color:#16a34a}.red{background:#fff;color:#c62828;border-color:#c62828}.wide{width:100%}.in{display:inline}
.badge{display:inline-block;border-radius:20px;padding:2px 9px;font-size:11px;font-weight:bold;color:#fff;margin-bottom:6px}
.badge.use,.badge.Expired{background:#c62828}.badge.Expiring{background:#c56a00}.badge.Safe{background:#16a34a}
.Expired-text{color:#c62828}.Expiring-text{color:#c56a00}.Safe-text{color:#16a34a}
.chip{display:inline-block;border:1px solid #cfe0d3;background:#fff;border-radius:20px;padding:7px 12px;margin:3px;color:#10261a;text-decoration:none;font-size:14px}
.chip.on{background:#16a34a;color:#fff}.row{display:flex;justify-content:space-between;align-items:center}
.switch{appearance:none;width:44px;height:24px;border-radius:20px;background:#bbb;padding:0;position:relative}
.switch:checked{background:#16a34a}.switch:after{content:'';position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#fff}
.switch:checked:after{left:22px}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;background:#fff;border-top:1px solid #ddd}
nav a{flex:1;text-align:center;padding:8px 0;color:#667;text-decoration:none;font-size:12px}nav a b{display:block;font-size:20px}nav a.on{color:#16a34a}"""

SCRIPT = """const d=document.getElementById('due');
if(d&&window.Notification&&Notification.permission==='granted'&&!sessionStorage.getItem('told')){
try{new Notification('ExpiryEye reminder',{body:d.textContent});sessionStorage.setItem('told','1')}catch(e){}}"""

def layout(body, path="/"):
    tabs = (("/", "&#8962;", "Home"), ("/inventory", "&#9638;", "Inventory"), ("/scan", "&#8862;", "Scan"),
            ("/history", "&#8634;", "History"), ("/reports", "&#9783;", "Reports"))
    nav = "".join(f"<a class='{'on' if u == path else ''}' href='{u}'><b>{i}</b>{n}</a>" for u, i, n in tabs)
    return ('<!DOCTYPE html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>ExpiryEye</title><style>{CSS}</style><header><a href='/'><span class='logo'>&#128065;</span> Expiry<span class='green'>Eye</span></a>"
            f"<a href='/settings'>&#9881;</a></header>{body}<nav>{nav}</nav><script>{SCRIPT}</script>")


# ---------- photo scanning ----------
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
DATE = re.compile(r"(?<![\d./-])(?:(\d{1,2})(?:\s*[./-]\s*|\s+))?(\d{1,2}|(?:%s)[A-Z]*)(?:\s*[./-]\s*|\s+)(20\d\d|\d\d)(?![\d./-])" % "|".join(MONTHS), re.I)

def find_dates(text):
    found, previous = [], ""
    for line in filter(None, map(str.strip, text.splitlines())):
        last = 0
        for m in DATE.finditer(line):
            before, last = line[last:m.start()], m.end()
            d, mon, y = m.groups()
            word = mon[0].isalpha()
            if not d and not word and len(y) != 4:
                continue
            if re.search(r"\b(MFG|MFD|PKD|PACKED|MANUFACTURED)\b", before, re.I) and not re.search("EXP|USE|BEST", before, re.I):
                continue
            month = MONTHS.index(mon[:3].upper()) + 1 if word else int(mon)
            year = int(y) + (2000 if len(y) == 2 else 0)
            try:
                day = int(d) if d else calendar.monthrange(year, month)[1]
                found.append((date(year, month, day).isoformat(), f"{previous} {line}".strip()[:60]))
            except ValueError:
                pass
        previous = line
    return sorted(found)

def scan(photo, mode):
    try:
        import pytesseract
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(photo))).convert("L")
        dates = find_dates(pytesseract.image_to_string(image))
    except Exception as err:
        return card("Scan failed: " + escape(str(err)))
    if not dates:
        return card("No date found. Try a closer photo, or <a href='/add'>type it in</a>.")
    if mode == "one":
        return card("Check this date against the package.") + add_page(None, {"expiry": dates[0][0]})
    out = "<h1>Use in this order</h1>"
    number = 0
    for d, label in dates:
        gone = date.fromisoformat(d) < date.today()
        if gone:
            title = '<span class="badge Expired">Expired</span>'
        else:
            number += 1
            title = '<span class="badge use">Use first</span>' if number == 1 else f"<b>{number}.</b>"
        link = escape(urlencode({"expiry": d}))
        out += card(f"{title}<br><b>{nice(d)}</b><br>{escape(label)}<br><a class='btn light' href='/add?{link}'>Add this</a>",
                    "first" if number == 1 and not gone else "")
    return out + card("Check every date against the package labels.")


# ---------- actions ----------
def read_product(form):
    name, qty = form["name"].strip(), int(form["qty"])
    date.fromisoformat(form["expiry"])
    if not name or qty < 1:
        raise ValueError
    return {"name": name, "cat": form.get("cat", "").strip(), "batch": form.get("batch", "").strip(),
            "qty": qty, "expiry": form["expiry"]}

def act(path, form, data):
    p = next((p for p in data["items"] if str(p["id"]) == form.get("id")), None)
    if path == "/add":
        new = read_product(form)
        data["items"].append({"id": data["next"], "total": new["qty"], **new})
        data["next"] += 1
    elif path == "/edit" and p:
        new = read_product(form)
        p["total"] = max(new["qty"], p.get("total", p["qty"]))
        p.update(new)
    elif path == "/delete" and p:
        data["items"].remove(p)
    elif path == "/done" and p and form["type"] in ("Consumed", "Wasted"):
        expired = days_left(p) < 0
        if expired != (form["type"] == "Wasted"):
            raise ValueError
        used = p["qty"] if expired else 1      # consume one at a time; waste all that is left
        p.setdefault("total", p["qty"])
        p["qty"] -= used
        if p["qty"] == 0:
            data["items"].remove(p)
        data["log"].append({"name": p["name"], "qty": used, "type": form["type"], "date": date.today().isoformat()})
    elif path == "/settings":
        days = int(form["days"])
        if days < 1:
            raise ValueError
        data.update(days=days, remind="remind" in form)
    elif path == "/erase":
        data.update(items=[], log=[])
    save(data)
    return "/" if path in ("/settings", "/erase") else "/inventory"


# ---------- server ----------
class Handler(BaseHTTPRequestHandler):
    def identify(self):
        found = re.search(r"\buid=([0-9a-f]{32})\b", self.headers.get("Cookie", ""))
        user.id = found.group(1) if found else secrets.token_hex(16)

    def cookie(self):
        self.send_header("Set-Cookie", f"uid={user.id}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax")

    def send(self, body, code=200, path=""):
        out = layout(body, path).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.cookie()
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self.identify()
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        page = PAGES.get(url.path)
        if not page:
            return self.send(card("Page not found"), 404)
        self.send(page(load(), q), path=url.path)

    def do_POST(self):
        self.identify()
        origin = self.headers.get("Origin")          # refuse forms sent by other websites
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.send(card("Blocked"), 403)
        length = int(self.headers.get("Content-Length", 0))
        if length > 15_000_000:
            return self.send(card("That photo is too large."), 413)
        body = self.rfile.read(length)
        if self.path == "/scan":
            head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
            parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                     for p in BytesParser(policy=policy.default).parsebytes(head + body).iter_parts()}
            return self.send(scan(parts.get("photo", b""), parts.get("mode", b"").decode()), path="/scan")
        try:
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            with lock:
                target = act(self.path, form, load())
        except (ValueError, KeyError):
            return self.send(card("Please check what you entered."), 400)
        self.send_response(303)
        self.send_header("Location", target)
        self.cookie()
        self.end_headers()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print(f"Open http://localhost:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
