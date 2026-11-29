content = open('D:/IcyCache/static/dashboard.html', 'r', encoding='utf-8').read()
# Look for div ids
for tag in ['total-entries', 'total-hits', 'hit-rate', 'entries', 'hits', 'misses', 'hit_rate', 'latency', 'semantic', 'status']:
    if f'id="{tag}"' in content or f'id=\'{tag}\'' in content:
        # find the position
        idx = content.find(f'id="{tag}"')
        if idx == -1:
            idx = content.find(f"id='{tag}'")
        if idx != -1:
            # get surrounding context
            start = max(0, idx - 50)
            end = min(len(content), idx + 80)
            print(f'Found id="{tag}" at pos {idx}: ...{content[start:end]}...')
        else:
            print(f'Not found: id="{tag}"')