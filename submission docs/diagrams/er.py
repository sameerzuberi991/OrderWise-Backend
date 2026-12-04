"""ER diagram generated from the SQLAlchemy models, so it matches the schema.
Run from OrderWise-Backend:  .venv/bin/python "submission docs/diagrams/er.py"  then  dot -Tpng er.dot -o er.png"""
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..")))
from app.models import Base
from sqlalchemy.dialects import postgresql

def type_name(col):
    try:
        return str(col.type.compile(dialect=postgresql.dialect())).lower().replace("timestamp with time zone", "timestamptz")
    except Exception:
        return type(col.type).__name__.lower()

lines = ['digraph er {', '  graph [rankdir=LR, fontname="Helvetica", nodesep=0.45, ranksep=1.3, pad=0.3, dpi=180];',
         '  node [shape=plain, fontname="Helvetica", fontsize=12];',
         '  edge [color="#5b6b7b", penwidth=1.2, fontname="Helvetica", fontsize=9, arrowhead=crow, arrowtail=tee, dir=both];']
for t in Base.metadata.sorted_tables:
    rows = []
    for c in t.columns:
        key = " (PK)" if c.primary_key else (" (FK)" if c.foreign_keys else "")
        name = f"<b>{c.name}</b>{key}" if c.primary_key else f"{c.name}{key}"
        rows.append(f'<tr><td align="left" port="{c.name}">{name}</td><td align="left"><font color="#5b6b7b">{type_name(c)}</font></td></tr>')
    lines.append(f'  {t.name} [label=<<table border="1" cellborder="0" cellspacing="0" cellpadding="4" color="#5b6b7b">'
                 f'<tr><td colspan="2" bgcolor="#d9e2f3"><b>{t.name}</b></td></tr>{"".join(rows)}</table>>];')
for t in Base.metadata.sorted_tables:
    for fk in t.foreign_keys:
        lines.append(f'  {fk.column.table.name} -> {t.name} [label="{fk.parent.name}"];')
lines.append('}')
open(os.path.join(here, "er.dot"), "w").write("\n".join(lines))
print(len(Base.metadata.tables), "tables")
