import base64, json, os, urllib.request

BASE = "http://127.0.0.1:8081"
KEY = "dev-secret"

def post(path, data):
    req = urllib.request.Request(
        f"{BASE}{path}", data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "X-Api-Key": KEY}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

# Ganti URL & target_cookies sesuai kebutuhan (LinkedIn / Shopee)
res = post("/sessions/start", {
    "url": "https://www.linkedin.com/login",
    "target_cookies": ["li_at", "JSESSIONID"],
})
sid = res["session_id"]

while not res.get("done"):
    with open("relay.jpg", "wb") as f:
        f.write(base64.b64decode(res["screenshot_b64"]))
    os.system("open relay.jpg")  # macOS: buka preview screenshot terbaru
    print("URL:", res["final_url"])
    cmd = input("Aksi (c x y | t x y text | enter x y text | q): ").split(" ", 3)
    if cmd[0] == "q":
        break
    elif cmd[0] == "c":
        payload = {"type": "click", "x": float(cmd[1]), "y": float(cmd[2])}
    elif cmd[0] in ("t", "enter"):
        payload = {"type": "type", "x": float(cmd[1]), "y": float(cmd[2]), "text": cmd[3], "press_enter": cmd[0] == "enter"}
    else:
        continue
    res = post(f"/sessions/{sid}/action", payload)

print("DONE:", res.get("done"), "COOKIES:", list((res.get("cookies") or {}).keys()))