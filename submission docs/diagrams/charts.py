"""Layers, sequence and Gantt figures (matplotlib). Run: python charts.py"""
from datetime import date
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import FancyBboxPatch, Patch

plt.rcParams.update({"font.family": ["Helvetica", "Arial Unicode MS"], "font.size": 12})
INK, EDGE = "#1f2d3d", "#5b6b7b"

def layers():
    rows = [("Presentation layer", ["Web app (React + TypeScript, role-based routes)  ·  In-app chat (REST + WebSocket)  ·  Mobile app (FYP-II)"], "#dcf1e4"),
            ("API layer", ["FastAPI routers: /auth  /me  /me/invoices  /orders  /inventory  /retailers  /analytics  /messages  /traces",
                           "Pydantic request/response models  ·  auth & role dependencies  ·  WebSocket auth in the first frame"], "#d9e2f3"),
            ("Business logic layer", ["Core engine (offers, pricing, floor, reorder, reminders, explanations)  ·  Reconciliation (OCR, extraction, matching)",
                                      "Chat agent (NLU: intent, product resolution, conversation)  ·  Order services (place, fulfil, totals)  ·  Celery jobs"], "#f6ead5"),
            ("Data access layer", ["SQLAlchemy 2 ORM models  ·  sessions per request / per job  ·  engine store & trace sink  ·  message repository"], "#eef1f4"),
            ("Data and external services", ["PostgreSQL + pgvector (Supabase)  ·  Redis (queue, conversations, pub/sub)  ·  Tesseract  ·  LLM API (Groq)"], "white")]
    fig, ax = plt.subplots(figsize=(11, 6.4), dpi=200); ax.set_xlim(0, 11); ax.set_ylim(0, 6.4); ax.axis("off")
    y = 6.25
    for title, lines, color in rows:
        h = 1.12
        ax.add_patch(FancyBboxPatch((0.15, y - h), 10.7, h - 0.08, boxstyle="round,pad=0,rounding_size=0.08",
                                    fc=color, ec=EDGE, lw=1.8))
        ax.text(0.4, y - 0.3, title, fontsize=15, fontweight="bold", color=INK, va="center")
        for i, l in enumerate(lines):
            ax.text(0.4, y - 0.62 - i * 0.26, l, fontsize=10.6, color=INK, va="center")
        y -= h + 0.05
    fig.savefig("layers.png", bbox_inches="tight", pad_inches=0.1, facecolor="white")

def sequence():
    parts = ["Retailer\n(app chat)", "Chat API\n/messages/ws", "Redis", "Worker + NLU", "Core engine", "PostgreSQL"]
    steps = [  # (from, to, label, dashed) or ("note", col, text) or ("sep", text)
        (0, 1, "“2 carton surf aur ek carton dalda”", False),
        (1, 5, "store message (unique per login + id)", False),
        (1, 2, "SET NX seen:{user}:{id} (drop repeats)", False),
        (1, 2, "queue process_inbound", False),
        (1, 0, "ack: stored message", True),
        (2, 3, "job", False),
        ("note", 3, "user → retailer; Groq → Intent (rules if it fails);\nmatch products; cartons → pieces"),
        (3, 4, "decide(intent, retailer)", False),
        (4, 5, "save trace (inputs, rules, outcome)", False),
        (4, 3, "Decision (items, prices, explanation, trace_id)", True),
        (3, 2, "conv:{user} = awaiting_confirm, pending quote", False),
        (3, 5, "send_message: store reply", False),
        (3, 2, "PUBLISH chat:{user}", False),
        (2, 1, "event", True),
        (1, 0, "push: quote + “haan / nahi?”", True),
        ("sep", "the retailer confirms"),
        (0, 1, "“haan”", False),
        (1, 3, "stored, queued (as above)", False),
        (3, 2, "claim the quote once (SET NX)", False),
        (3, 5, "place_order(quote) → pending order", False),
        (3, 2, "send_message → PUBLISH", False),
        (1, 0, "“Order #N confirm ho gaya”", True),
    ]
    n = len(steps); W = 2.0; top = n * 0.52 + 1.0
    fig, ax = plt.subplots(figsize=(W * len(parts) + 0.4, top * 0.62), dpi=200)
    ax.set_xlim(-1.3, W * (len(parts) - 1) + 0.6 + 0.4); ax.set_ylim(-0.2, top + 0.3); ax.axis("off")
    xs = [i * W for i in range(len(parts))]
    for x, p in zip(xs, parts):
        ax.add_patch(FancyBboxPatch((x - 0.85, top - 0.55), 1.7, 0.75, boxstyle="round,pad=0,rounding_size=0.05",
                                    fc="#d9e2f3", ec=EDGE, lw=1.8))
        ax.text(x, top - 0.18, p, ha="center", va="center", fontsize=10.5, color=INK)
        ax.plot([x, x], [0, top - 0.55], ls=(0, (4, 3)), color="#8a96a3", lw=1.2)
    y = top - 1.15
    for s in steps:
        if s[0] == "note":
            ax.text(xs[s[1]] + 0.15, y + 0.12, s[2], fontsize=9.5, color=INK, va="center")
            ax.annotate("", xy=(xs[s[1]] + 0.06, y), xytext=(xs[s[1]] + 0.06, y + 0.25),
                        arrowprops=dict(arrowstyle="->", color=INK, connectionstyle="arc3,rad=-0.6", lw=1.4))
            y -= 0.65; continue
        if s[0] == "sep":
            ax.plot([-0.5, xs[-1] + 0.5], [y + 0.05, y + 0.05], ls=":", color="#8a96a3", lw=1)
            ax.text(xs[len(xs) // 2] - W / 2, y + 0.18, s[1], ha="center", fontsize=9.5, style="italic", color=EDGE)
            y -= 0.5; continue
        a, b, label, dashed = s
        x0, x1 = xs[a], xs[b]; d = 0.1 if x1 > x0 else -0.1
        ax.annotate("", xy=(x1 - d, y), xytext=(x0 + d, y),
                    arrowprops=dict(arrowstyle="->", color=INK, lw=1.4, ls="--" if dashed else "-"))
        ax.text((x0 + x1) / 2, y + 0.08, label, ha="center", va="bottom", fontsize=9.5, color=INK)
        y -= 0.5
    fig.savefig("sequence_chat_order.png", bbox_inches="tight", pad_inches=0.1, facecolor="white")

def gantt():
    D = lambda m, d, y=2026: date(y, m, d)
    tasks = [("Proposal & defense", D(8, 1), D(8, 31), "done"),
             ("Literature review, SRS/SDS", D(9, 1), D(12, 4), "done"),
             ("Shared foundation (FastAPI, schema, auth, TS web)", D(11, 15), D(11, 19), "done"),
             ("Retailer APIs + dashboard (Sameer)", D(10, 1), D(11, 30), "done"),
             ("Reconciliation v1 (Sameer)", D(11, 19), D(11, 30), "done"),
             ("In-app chat agent + NLU (Unaiza)", D(10, 1), D(12, 3), "done"),
             ("Engine v1 + traces (Faizan)", D(10, 1), D(12, 4), "done"),
             ("Integration & FYP-I demo", D(11, 28), D(12, 7), "prog"),
             ("Negotiation + distributor features", D(1, 1, 2027), D(2, 28, 2027), "plan"),
             ("Mobile app, offline sync, robustness", D(3, 1, 2027), D(4, 30, 2027), "plan"),
             ("LLM-as-judge evaluation", D(3, 1, 2027), D(4, 30, 2027), "plan"),
             ("Testing, manuals, final report & defense", D(4, 15, 2027), D(5, 31, 2027), "plan")]
    col = {"done": "#3a8f62", "prog": "#d28b22", "plan": "#8197bd"}
    fig, ax = plt.subplots(figsize=(11.2, 4.0), dpi=200)
    for i, (name, a, b, s) in enumerate(tasks):
        ax.barh(i, mdates.date2num(b) - mdates.date2num(a), left=mdates.date2num(a), height=0.6, color=col[s])
    ax.set_yticks(range(len(tasks))); ax.set_yticklabels([t[0] for t in tasks]); ax.invert_yaxis()
    ax.xaxis.set_major_locator(mdates.MonthLocator()); ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y"))
    ax.set_xlim(mdates.date2num(D(8, 1)), mdates.date2num(D(6, 15, 2027)))
    ax.grid(axis="x", color="#e2e2e2"); ax.set_axisbelow(True)
    for sp in ("top", "right"): ax.spines[sp].set_visible(False)
    ev = mdates.date2num(D(12, 7)); ax.axvline(ev, color="#c0392b", ls="--", lw=1.4)
    ax.text(ev + 3, -0.2, "FYP-I evaluation\n7 Dec 2026", color="#c0392b", fontsize=9.5, va="top")
    ax.legend(handles=[Patch(color=col["done"], label="Done"), Patch(color=col["prog"], label="In progress"),
                       Patch(color=col["plan"], label="Planned (FYP-II)")], loc="upper right", frameon=False, fontsize=10)
    fig.savefig("gantt.png", bbox_inches="tight", pad_inches=0.1, facecolor="white")

layers(); sequence(); gantt()
