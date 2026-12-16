"""Attribute chunk text to its actual source pages, excluding pipeline labels."""
import re

def page_bodies(chunk):
    if not chunk.get('page'): return []
    body = re.sub(r"^\[[^\]\n]*\]\n", "", chunk['text'])
    body = re.sub(r"\((?:pipeline )?check: [^)]*\)", "", body)
    if chunk.get('locations'):
        parts = re.split(r"\[PDF page (\d+)\] ", body)
        return [(int(parts[i]), parts[i+1].strip()) for i in range(1,len(parts),2)]
    return [(chunk['page'],body)]
