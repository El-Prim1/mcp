import urllib.request, json

# health
for url in ["http://127.0.0.1:8000/health"]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            print(url, r.status, r.read().decode()[:100])
    except Exception as e:
        print(url, "ERROR:", repr(e))
