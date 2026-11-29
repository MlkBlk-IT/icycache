import re
with open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8') as f:
    content = f.read()

for tag in ['total-entries', 'total-hits', 'hit-rate', 'kEntries', 'kHits', 'kHitRate']:
    pattern = f'<span id="{tag}">' if tag != 'kEntries' and tag != 'kHits' and tag != 'kHitRate' else f'id="{tag}">'
    # Try different patterns
    patterns = [
        f'<span id="{tag}">',
        f'v num" id="{tag}">',
        f'v num" id=\'{tag}\'>',
    ]
    found = False
    for p in patterns:
        if p in content:
            idx = content.index(p)
            end = content.index('</', idx)
            val = content[idx+len(p):end]
            print(f"{tag}: {val} (pattern: {p})")
            found = True
            break
    if not found:
        print(f"{tag}: NOT FOUND")

print()
print('Chart.js:', 'Chart' in content)
print('hrChart canvas:', 'hrChart' in content)
print('modelsChart canvas:', 'modelsChart' in content)
print('latChart canvas:', 'latChart' in content)