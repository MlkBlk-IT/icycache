import json, subprocess, re

# Read current dashboard
with open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8') as f:
    content = f.read()

# Get real API data
result = subprocess.run(['curl', '-s', 'http://127.0.0.1:8080/api/dashboard-stats'], capture_output=True, text=True)
api = json.loads(result.stdout)
s = api['stats']

te = s['total_entries']
th = s['total_hits']
hr = th/te*100 if te else 0
p = s.get('by_provider', {})
m = s.get('by_model', {})

# Update KPI values in the dashboard
# Update total entries
content = re.sub(r'<span id="total-entries">[^<]*</span>', f'<span id="total-entries">{te}</span>', content)
# Update total hits  
content = re.sub(r'<span id="total-hits">[^<]*</span>', f'<span id="total-hits">{th}</span>', content)
# Update hit rate
content = re.sub(r'<span id="hit-rate">[^<]*</span>', f'<span id="hit-rate">{hr:.2f}%</span>', content)

# Add Chart.js CDN if not present
if 'Chart' not in content:
    chart_js = '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0"></script>'
    content = content.replace('src="/static/three.min.js"', f'src="/static/three.min.js">{chart_js}', 1)

# Add hit rate time series chart canvas
hr_chart = '''
  <article class="glass pad s4"><div class="hd"><div><h2>Hit Rate Over Time</h2><small>real-time</small></div></div>
  <canvas id="hrChart" style="height:200px"></canvas></article>'''
# Insert before Models section
pos = content.find('<article class="glass pad s5"><div class="hd"><div><h2>Models</h2>')
if pos > 0:
    content = content[:pos] + hr_chart + content[pos:]

# Add models chart canvas too  
models_chart = '''
  <article class="glass pad s4"><div class="hd"><div><h2>Models Activity</h2><small>by access count</small></div></div>
  <canvas id="modelsChart" style="height:200px"></canvas></article>'''
pos2 = content.find('<div id="models"><div class="empty">—</div></div>')
if pos2 > 0:
    content = content[:pos2] + models_chart + content[pos2:]

# Add latency chart
lat_chart = '''
  <article class="glass pad s4"><div class="hd"><div><h2>Latency Over Time</h2><small>HIT vs MISS ms</small></div></div>
  <canvas id="latChart" style="height:200px"></canvas></article>'''
pos3 = content.find('<article class="glass pad s12 hero3d">')
if pos3 > 0:
    content = content[:pos3] + lat_chart + content[pos3:]

with open('D:/IcyCache/static/dashboard.html', 'w', encoding='utf-8') as f:
    f.write(content)

print(f'Updated: entries={te}, hits={th}, rate={hr:.1f}%')
print('Canvas charts added for HR, Models, Latency')