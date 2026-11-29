content = open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8').read()
# Look for the script section that fetches data
import re
# Look for fetch calls
matches = re.findall(r'fetch\([^)]+\)', content)
for m in matches[:10]:
    print(m)
print('---')
# Look for div ids
for tag in ['total-entries', 'total-hits', 'hit-rate', 'entries', 'hits', 'misses', 'hit_rate', 'latency', 'semantic']:
    if f'id="{tag}"' in content or f'id=\'{tag}\'' in content:
        print(f'Found id="{tag}"')