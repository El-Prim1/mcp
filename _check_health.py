import urllib.request

for url in ["https://tracing-employee-fiddle.ngrok-free.dev/health", "http://127.0.0.1:8000/health"]:
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            print(url, r.status, r.read().decode()[:200])
    except Exception as e:
        print(url, "ERROR:", e)
