import re
with open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8') as f:
    content = f.read()

for tag in ['total-entries', 'total-hits', 'hit-rate']:
    pattern = f'<span id="{tag}">'
    if pattern in content:
        idx = content.index(pattern)
        end = content.index('</span>', idx)
        val = content[idx+len(pattern):end]
        print(f"{tag}: {val}")
    else:
        print(f"{tag}: NOT FOUND")

if 'chart.js' in content.lower() or 'Chart' in content:
    print("\nChart.js: FOUND")
else:
    print("\nChart.js: NOT FOUND")

for cid in ['hrChart', 'modelsChart', 'latChart']:
    if f'id="{cid}"' in content or f'id=\'{cid}\'' in content:
        print(f"Canvas {cid}: FOUND")
    else:
        print(f"Canvas {cid}: NOT FOUND")