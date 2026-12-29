"""
TinyBox Framework — Easter Egg Page for Curious Tunnel Wanderers (GET /)
Strictly safe: exposes zero secrets, zero container data, and zero host IPs.
"""
from html import escape
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from host_guard import CONTROL_PLANE_URL, EXPECTED_HOSTNAME, NODE_NAME, NODE_TIER


def _render_easter_egg_html() -> str:
    safe_host = escape(EXPECTED_HOSTNAME)
    safe_node = escape(NODE_NAME)
    safe_tier = escape(NODE_TIER.upper())
    tier_tagline = (
        "Dedicated core compute node"
        if NODE_TIER == "dedicated"
        else "Community-powered compute node"
    )
    tier_accent = "#00E599" if NODE_TIER == "dedicated" else "#FBBF24"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_node} | TinyBox Compute Node</title>
  <style>
    :root {{
      --bg: #0c0d0d;
      --surface: #131415;
      --border: #242628;
      --text: #ffffff;
      --muted: #94979e;
      --mint: #00e599;
      --tier: {tier_accent};
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      display: grid;
      place-items: center;
      padding: 24px;
    }}
    main {{
      width: 100%;
      max-width: 620px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 32px;
    }}
    .top {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .brand {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
      font-weight: 600;
      font-size: 16px;
      letter-spacing: -0.02em;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid rgba(255, 255, 255, 0.12);
      background: rgba(255, 255, 255, 0.04);
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 11px;
      color: var(--tier);
    }}
    .dot {{
      width: 7px;
      height: 7px;
      border-radius: 999px;
      background: var(--mint);
    }}
    h1 {{
      margin: 24px 0 10px;
      font-size: 26px;
      line-height: 1.25;
      letter-spacing: -0.02em;
    }}
    p {{
      margin: 0 0 18px;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.65;
    }}
    code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 12px;
      color: #e4e7ec;
      background: #0c0d0d;
      border: 1px solid var(--border);
      padding: 2px 6px;
      border-radius: 6px;
    }}
    .terminal {{
      margin: 20px 0;
      background: #0c0d0d;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 12px;
      line-height: 1.6;
      color: #c9ccd1;
    }}
    .prompt {{
      color: var(--mint);
      user-select: none;
    }}
    .term-log {{
      min-height: 64px;
      max-height: 150px;
      overflow-y: auto;
      white-space: pre-wrap;
      margin-bottom: 10px;
    }}
    .term-input-row {{
      display: flex;
      align-items: center;
      gap: 8px;
      border-top: 1px solid #1c1e20;
      padding-top: 10px;
    }}
    .term-input {{
      flex: 1;
      background: transparent;
      border: 0;
      color: #ffffff;
      font-family: inherit;
      font-size: 12px;
      outline: none;
    }}
    .actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 22px;
    }}
    a.btn, button.btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 40px;
      padding: 0 16px;
      border-radius: 10px;
      font-size: 13px;
      font-weight: 600;
      text-decoration: none;
      cursor: pointer;
      transition: opacity 0.15s ease, border-color 0.15s ease;
    }}
    a.btn:focus-visible, button.btn:focus-visible, .term-input:focus-visible {{
      outline: 2px solid var(--mint);
      outline-offset: 2px;
    }}
    .btn-primary {{
      background: var(--mint);
      color: #0c0d0d;
      border: 1px solid var(--mint);
    }}
    .btn-primary:hover {{ opacity: 0.9; }}
    .btn-ghost {{
      background: #0c0d0d;
      color: #e4e7ec;
      border: 1px solid var(--border);
    }}
    .btn-ghost:hover {{ border-color: var(--mint); color: #ffffff; }}
    .foot {{
      margin-top: 20px;
      padding-top: 14px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 11px;
      color: #6d7078;
    }}
  </style>
</head>
<body>
  <main>
    <div class="top">
      <div class="brand">
        <svg width="24" height="24" viewBox="0 0 28 28" fill="none" aria-hidden="true">
          <rect x="1.5" y="1.5" width="25" height="25" rx="6" stroke="#00E599" stroke-width="2.4" />
          <path d="M8.5 11.2L14 8l5.5 3.2v5.6L14 20l-5.5-3.2v-5.6Z" fill="#00E599" fill-opacity="0.18" stroke="#00E599" stroke-width="1.8" stroke-linejoin="round" />
          <path d="M14 8v12M8.5 11.2L14 14.4l5.5-3.2" stroke="#00E599" stroke-width="1.6" stroke-linejoin="round" />
        </svg>
        <span>tinybox</span>
      </div>
      <div class="badge">
        <span class="dot" aria-hidden="true"></span>
        <span>{safe_tier} NODE</span>
      </div>
    </div>

    <h1>You found a quiet engine room.</h1>
    <p>
      This endpoint (<code>{safe_host}</code>) is a headless {tier_tagline.lower()} for TinyBox.
      There is no public dashboard here, just isolated containers humming along behind a locked tunnel.
    </p>

    <div class="terminal" aria-label="Interactive node easter egg console">
      <div id="term-log" class="term-log">$ status
node: {safe_node} ({safe_tier.lower()})
mood: caffeinated and waiting for containers
hint: try typing "help", "ping", "sudo", or "coffee" below.</div>
      <form id="term-form" class="term-input-row">
        <span class="prompt" aria-hidden="true">{safe_node}$</span>
        <label for="term-cmd" style="position:absolute;width:1px;height:1px;overflow:hidden;">Command</label>
        <input id="term-cmd" class="term-input" type="text" autocomplete="off" placeholder="type a command..." />
      </form>
    </div>

    <div class="actions">
      <a class="btn btn-primary" href="{CONTROL_PLANE_URL}">Open TinyBox Console</a>
      <a class="btn btn-ghost" href="{CONTROL_PLANE_URL}/donate">Donate a Spare PC</a>
      <button id="poke-btn" class="btn btn-ghost" type="button">Poke the Box</button>
    </div>

    <div class="foot">
      <span>{safe_host}</span>
      <span>HTTP 200 OK (no secrets here)</span>
    </div>
  </main>

  <script>
    const log = document.getElementById("term-log");
    const form = document.getElementById("term-form");
    const input = document.getElementById("term-cmd");
    const pokeBtn = document.getElementById("poke-btn");
    let pokes = 0;

    function writeLine(cmd, out) {{
      log.textContent += "\\n$ " + cmd + "\\n" + out;
      log.scrollTop = log.scrollHeight;
    }}

    const replies = {{
      help: "available commands: help, ping, whoami, sudo, coffee, ls, clear",
      ping: "pong! (0.42ms from inside the tunnel)",
      whoami: "a curious traveler who inspects subdomains",
      sudo: "nice try. cap_drop=['ALL'] and no-new-privileges:true send their regards.",
      coffee: "HTTP 418: I'm a teapot (and also a Docker worker).",
      ls: "nothing_to_see_here.txt   totally_not_api_keys.enc   hamster_wheel.service",
    }};

    form.addEventListener("submit", (e) => {{
      e.preventDefault();
      const raw = (input.value || "").trim();
      input.value = "";
      if (!raw) return;
      const key = raw.toLowerCase().split(" ")[0];
      if (key === "clear") {{
        log.textContent = "console cleared. still no secrets here.";
        return;
      }}
      writeLine(raw, replies[key] || ("command not found: " + key + " (try 'help')"));
    }});

    pokeBtn.addEventListener("click", () => {{
      pokes += 1;
      const msgs = [
        "boop. container hamsters are spinning normally.",
        "hey, that tickles the cooling fan.",
        "still running smoothly. go deploy a bot on tinybox!",
        "achievement unlocked: persistent subdomain explorer (" + pokes + " pokes).",
      ];
      writeLine("poke #" + pokes, msgs[Math.min(pokes - 1, msgs.length - 1)]);
    }});
  </script>
</body>
</html>
"""


def create_easter_egg_router() -> APIRouter:
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse, include_in_schema=False)
    def tunnel_easter_egg():
        return HTMLResponse(content=_render_easter_egg_html(), status_code=200)

    return router
