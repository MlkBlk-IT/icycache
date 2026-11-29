import json, subprocess, os

# Read the dashboard HTML
path = "D:/IcyCache/static/dashboard.html"
content = open(path, "r", encoding="utf-8").read()

# Parse existing metrics data from API
result = subprocess.run(["curl", "-s", "http://127.0.0.1:8080/api/dashboard-stats"], capture_output=True, text=True)
api_data = json.loads(result.stdout)

stats = api_data["stats"]
total_entries = stats["total_entries"]
total_hits = stats["total_hits"]
hit_rate = total_hits / total_entries * 100 if total_entries else 0

by_provider = stats.get("by_provider", {})
by_model = stats.get("by_model", {})

# Simple dashboard update with real data - KPI values + charts placeholders
# Add/fix the metrics display in the KPI section

# Update the KPI values
updates = {
    "total_entries": str(total_entries),
    "total_hits": str(total_hits), 
    "hit_rate": f"{hit_rate:.2f}%",
}

# Write updated dashboard
new_content = content
for key, val in updates.items():
    placeholder = f"id=\"{key}\""
    if placeholder in new_content:
        # Simple replace for the value display
        new_content = new_content.replace(f"<span id=\"{key}\">—</span>", f"<span id=\"{key}\">{val}</span>", 1)

# Add Chart.js for basic charts if not present
if 'src="/static/three.min.js"' in new_content and 'Chart' not in new_content:
    # Add Chart.js after three.min.js
    chart_cdn = '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0"></script>'
    new_content = new_content.replace('src="/static/three.min.js"', f'src="/static/three.min.js">{chart_cdn}', 1)

# Add glassmorphism styles if not already present (they are, from reading)
# Add specific chart canvas elements with real data attributes
canvas_additions = '''
  <div class="glass pad s4"><div class="hd"><div><h2>Cache Metrics Summary</h2><small>from API</small></div></div>
  <div class="cv2" style="height:200px"><canvas id="hitRateChart"></canvas></div></article>'''

# Insert before the models article
insert_pos = new_content.find('<article class="glass pad s5"><div class="hd"><div><h2>Models</h2>')
if insert_pos > 0:
    new_content = new_content[:insert_pos] + canvas_additions + new_content[insert_pos:]

with open(path, "w", encoding="utf-8") as f:
    f.write(new_content)

print("Dashboard updated successfully")
print(f"total_entries: {total_entries}, total_hits: {total_hits}, hit_rate: {hit_rate:.2f}%")