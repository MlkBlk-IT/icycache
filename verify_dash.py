import json, subprocess, re

# Read the updated dashboard
with open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8') as f:
    content = f.read()

# Verify the key metrics are embedded
checks = [
    ('total-entries', '1050' in content),
    ('total-hits', '40' in content),
    ('hit-rate', '3.8' in content or '3.80' in content),
    ('Chart.js', 'chart.js' in content.lower()),
]

print('Dashboard verification:')
for name, ok in checks:
    print(f'  {name}: {"PASS" if ok else "FAIL"}')

# Also verify the canvas elements were added
canvas_checks = ['hrChart', 'modelsChart', 'latChart']
print()
print('Chart canvases:')
for c in canvas_checks:
    print(f'  {c}: {"PASS" if c in content else "FAIL"}')

# Show the actual values that should appear
print()
print('Actual values in HTML:')
m = re.search(r'<span id="total-entries">(\d+)</span>', content)
if m:
    print(f'  total-entries: {m.group(1)}')
m = re.search(r'<span id="total-hits">(\d+)</span>', content)
if m:
    print(f'  total-hits: {m.group(1)}')
m = re.search(r'<span id="hit-rate">([^<]+)</span>', content)
if m:
    print(f'  hit-rate: {m.group(1)}')