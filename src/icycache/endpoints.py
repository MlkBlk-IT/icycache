from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI()

@app.get("/health")
def read_health():
    return {"status": "ok"}

@app.get("/api/stats")
def read_stats():
    return {"stats": {"hits": 10, "misses": 5}}

@app.get("/stats")
def read_stats():
    return {"stats": {"hits": 10, "misses": 5}}

@app.get("/metrics")
def read_metrics():
    return {"metrics": {"hit_rate": 0.67}}

@app.get("/api/dashboard-stats")
def read_dashboard_stats():
    return {"dashboard_stats": {"hits": 10, "misses": 5, "hit_rate": 0.67}}