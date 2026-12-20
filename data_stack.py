"""Render just the storage and messaging resources for a Mac-based worker."""
from pathlib import Path
template = Path("stack.yaml").read_text()
print(template[:template.index("  Vpc:")].replace("Single-host forecast lab with no inbound network access","Forecast storage and messaging"))
print(template[template.index("Resources:"):template.index("  Role:")])
print("Outputs:")
print(template[template.index("  Uploads:"):])
