"""The admin's HTML. Jinja escapes every value, so data can't add code to a page."""
from ..exceptions import ImproperlyConfigured

try:
    from jinja2 import DictLoader, Environment, StrictUndefined
except ImportError as exc:
    raise ImproperlyConfigured(
        'The admin needs an extra package. Run: pip install "rango-api[admin]"'
    ) from exc

STYLE = """
:root { color-scheme: light dark;
  --bg: light-dark(#f6f7f5, #161917); --panel: light-dark(#fff, #1f2320);
  --text: light-dark(#1c211e, #e6eae7); --muted: light-dark(#5d6661, #9aa49e);
  --line: light-dark(#dfe3df, #333a35); --accent: light-dark(#1b6b46, #7fd0a6);
  --on-accent: light-dark(#fff, #10201a); --bad: light-dark(#a92a1f, #ff9f94); }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.5 system-ui, sans-serif; }
a { color: var(--accent); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
header { display: flex; flex-wrap: wrap; gap: 4px 16px; align-items: center;
  padding: 10px 20px; background: var(--panel); border-bottom: 1px solid var(--line); }
header .site { font-weight: 650; text-decoration: none; color: inherit; margin-right: auto; }
header span { color: var(--muted); }
main { max-width: 1100px; margin: 0 auto; padding: 24px 20px 60px; }
main.narrow { max-width: 640px; }
h1 { font-size: 24px; line-height: 1.25; margin: 0; overflow-wrap: anywhere; }
h2 { font-size: 14px; color: var(--muted); font-weight: 600; margin: 24px 0 8px; }
nav { color: var(--muted); margin-bottom: 6px; font-size: 14px; }
.top { display: flex; flex-wrap: wrap; gap: 12px; align-items: center;
  justify-content: space-between; margin-bottom: 18px; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; }
.pad { padding: 20px; }
.models { list-style: none; margin: 0; padding: 0; }
.models li { display: flex; justify-content: space-between; gap: 16px; padding: 10px 16px; }
.models li + li { border-top: 1px solid var(--line); }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 9px 14px; border-bottom: 1px solid var(--line);
  white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
th { font-size: 13px; font-weight: 600; color: var(--muted); }
th a { color: inherit; }
label { display: block; font-weight: 600; margin-bottom: 4px; }
input, select, textarea { width: 100%; padding: 8px 10px; font: inherit; color: inherit;
  background: var(--bg); border: 1px solid var(--line); border-radius: 6px; }
input, select:not([multiple]) { height: 40px; }
.filters input, .filters select { background: var(--panel); }
input[type=checkbox] { width: 18px; height: 18px; margin: 0; }
.check { display: flex; gap: 8px; align-items: center; }
.check label { margin: 0; }
textarea { min-height: 110px; resize: vertical; }
select[multiple] { min-height: 130px; }
.field { margin-bottom: 18px; }
.help { color: var(--muted); font-size: 14px; margin: 4px 0 0; }
.error { color: var(--bad); margin: 4px 0 0; }
.note { padding: 10px 14px; margin-bottom: 18px; border-left: 3px solid var(--accent);
  background: var(--panel); }
.note.bad { border-color: var(--bad); }
button, .button { display: inline-block; padding: 8px 16px; font: inherit; font-weight: 600;
  border: 1px solid var(--accent); border-radius: 6px; cursor: pointer;
  background: var(--accent); color: var(--on-accent); text-decoration: none; }
button.quiet { background: none; border-color: var(--line); color: inherit; font-weight: 400;
  padding: 4px 12px; }
button.danger { background: var(--bad); border-color: var(--bad);
  color: light-dark(#fff, #2b0c08); }
.row { display: flex; flex-wrap: wrap; gap: 12px 16px; align-items: center; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; margin-bottom: 16px; }
.filters div { flex: 0 1 190px; }
.bad { color: var(--bad); }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 6px 18px; margin: 0; }
dt { color: var(--muted); } dd { margin: 0; overflow-wrap: anywhere; }
form.inline { display: inline; }
"""

_TEMPLATES = {
"base.html": """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}{% endblock %} · {{ site }} admin</title>
<style nonce="{{ nonce }}">{{ style }}</style>
</head>
<body>
{% if user.is_authenticated and user.is_staff %}
<header>
<a class="site" href="{{ base }}/">{{ site }} admin</a>
<span>{{ user.username }}</span>
<form class="inline" method="post" action="{{ base }}/logout"><button class="quiet">Log out</button></form>
</header>
{% endif %}
<main{% block main %}{% endblock %}>
{% if message %}<p class="note" role="status">{{ message }}</p>{% endif %}
{% block content %}{% endblock %}
</main>
</body>
</html>
""",
"index.html": """{% extends "base.html" %}
{% block title %}Home{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<h1>Your data</h1>
{% for app, admins in groups %}
<h2>{{ app }}</h2>
<ul class="models panel">
{% for admin in admins %}
<li><a href="{{ base }}/data/{{ admin.slug }}">{{ admin.title }}</a></li>
{% endfor %}
</ul>
{% else %}
<p>No models are registered yet. Add them in an app's <code>admin.py</code>.</p>
{% endfor %}
{% endblock %}
""",
"list.html": """{% extends "base.html" %}
{% block title %}{{ admin.title }}{% endblock %}
{% block content %}
<nav><a href="{{ base }}/">Home</a></nav>
<div class="top">
<h1>{{ admin.title }}</h1>
{% if can_add %}<a class="button" href="{{ base }}/data/{{ admin.slug }}/add">Add</a>{% endif %}
</div>
{% if admin.search_fields or filters %}
<form class="filters" method="get" action="{{ base }}/data/{{ admin.slug }}">
{% if admin.search_fields %}
<div><label for="search">Search</label>
<input type="search" id="search" name="search" value="{{ search }}"></div>
{% endif %}
{% for f in filters %}
<div><label for="f-{{ f.name }}">{{ f.label }}</label>
{% if f.kind == "select" %}
<select id="f-{{ f.name }}" name="{{ f.name }}"><option value="">Any</option>
{% for value, label in f.options %}<option value="{{ value }}"{% if value == f.value %} selected{% endif %}>{{ label }}</option>{% endfor %}
</select>
{% else %}<input id="f-{{ f.name }}" name="{{ f.name }}" value="{{ f.value }}">{% endif %}
{% if f.error %}<p class="error">{{ f.error }}</p>{% endif %}
</div>
{% endfor %}
{% if sort %}<input type="hidden" name="sort" value="{{ sort }}">{% endif %}
<button>Apply</button>
{% if is_filtered %}<a href="{{ base }}/data/{{ admin.slug }}">Clear</a>{% endif %}
</form>
{% endif %}
{% if rows %}
<div class="panel scroll" tabindex="0" role="region" aria-label="{{ admin.title }}">
<table>
<thead><tr>
{% for label, url, arrow in headings %}
<th scope="col">{% if url %}<a href="{{ url }}">{{ label }}</a>{% else %}{{ label }}{% endif %} {{ arrow }}</th>
{% endfor %}
</tr></thead>
<tbody>
{% for key, cells in rows %}
<tr>{% for cell in cells %}<td>{% if loop.first %}<a href="{{ base }}/data/{{ admin.slug }}/edit?id={{ key }}">{{ cell }}</a>{% else %}{{ cell }}{% endif %}</td>{% endfor %}</tr>
{% endfor %}
</tbody>
</table>
</div>
{% else %}
<p>{% if is_filtered %}Nothing matches. <a href="{{ base }}/data/{{ admin.slug }}">Show everything</a>{% else %}Nothing here yet.{% endif %}</p>
{% endif %}
<p class="row">
<span>{{ count }} in total</span>
{% if pages > 1 %}<span>Page {{ number }} of {{ pages }}</span>{% endif %}
{% if previous %}<a href="{{ previous }}" rel="prev">Previous</a>{% endif %}
{% if following %}<a href="{{ following }}" rel="next">Next</a>{% endif %}
</p>
{% endblock %}
""",
"form.html": """{% extends "base.html" %}
{% block title %}{{ label or "Add " ~ admin.title }}{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<nav><a href="{{ base }}/">Home</a> / <a href="{{ base }}/data/{{ admin.slug }}">{{ admin.title }}</a></nav>
<div class="top"><h1>{{ label or "Add " ~ admin.title }}</h1></div>
{% if invalid %}<div class="note bad" role="alert">{% for error in errors %}{{ error }} {% else %}Nothing was saved. Please correct the fields below.{% endfor %}</div>{% endif %}
<form class="panel pad" method="post">
{% for f in entries %}
{% set described %}{% if f.error %} aria-invalid="true" aria-describedby="e-{{ f.name }}"{% elif f.help %} aria-describedby="h-{{ f.name }}"{% endif %}{% endset %}
<div class="field">
{% if f.kind == "checkbox" %}
<div class="check"><input type="checkbox" id="f-{{ f.name }}" name="{{ f.name }}" value="true"{% if f.value == "true" %} checked{% endif %}{{ described }}>
<label for="f-{{ f.name }}">{{ f.label }}</label></div>
{% else %}
<label for="f-{{ f.name }}">{{ f.label }}{% if f.required %} *{% endif %}</label>
{% if f.kind == "textarea" %}
<textarea id="f-{{ f.name }}" name="{{ f.name }}"{% if f.required %} required{% endif %}{{ described }}>
{{ f.value }}</textarea>
{% elif f.kind == "select" %}
<select id="f-{{ f.name }}" name="{{ f.name }}"{% if f.required %} required{% endif %}{{ described }}>
<option value="">–</option>
{% for value, label in f.options %}<option value="{{ value }}"{% if value == f.value %} selected{% endif %}>{{ label }}</option>
{% endfor %}</select>
{% elif f.kind == "many" %}
<select multiple id="f-{{ f.name }}" name="{{ f.name }}"{{ described }}>
{% for value, label in f.options %}<option value="{{ value }}"{% if value in f.selected %} selected{% endif %}>{{ label }}</option>
{% endfor %}</select>
{% else %}
<input type="{{ 'text' if f.kind == 'ids' else f.kind }}" id="f-{{ f.name }}" name="{{ f.name }}" value="{{ f.value }}"{% if f.max_length %} maxlength="{{ f.max_length }}"{% endif %}{% if f.kind == "datetime-local" %} step="any"{% endif %}{% if f.kind == "password" %} autocomplete="new-password"{% endif %}{% if f.required %} required{% endif %}{{ described }}>
{% endif %}
{% endif %}
{% if f.error %}<p class="error" id="e-{{ f.name }}">{{ f.error }}</p>{% elif f.help %}<p class="help" id="h-{{ f.name }}">{{ f.help }}</p>{% endif %}
</div>
{% endfor %}
<div class="row"><button>Save</button>
{% if has_passwords %}<a href="{{ base }}/data/{{ admin.slug }}/password?id={{ key }}">Set password</a>{% endif %}
{% if can_delete %}<a class="bad" href="{{ base }}/data/{{ admin.slug }}/delete?id={{ key }}">Delete…</a>{% endif %}
</div>
</form>
{% if readonly %}
<h2>Not editable</h2>
<dl class="panel pad">{% for name, value in readonly %}<dt>{{ name }}</dt><dd>{{ value }}</dd>{% endfor %}</dl>
{% endif %}
{% endblock %}
""",
"delete.html": """{% extends "base.html" %}
{% block title %}Delete {{ label }}{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<nav><a href="{{ base }}/">Home</a> / <a href="{{ base }}/data/{{ admin.slug }}">{{ admin.title }}</a></nav>
<div class="top"><h1>Delete “{{ label }}”?</h1></div>
{% if error %}<p class="note bad" role="alert">{{ error }}</p>{% endif %}
<form class="panel pad" method="post">
{% if related %}
<p>This also deletes everything that belongs to it:</p>
<ul>{% for name, count, more in related %}<li>{{ name }}: {% if more %}at least {% endif %}{{ count }}</li>{% endfor %}</ul>
{% endif %}
<p>This can't be undone.</p>
<div class="row"><button class="danger">Delete</button>
<a href="{{ base }}/data/{{ admin.slug }}/edit?id={{ key }}">Cancel</a></div>
</form>
{% endblock %}
""",
"password.html": """{% extends "base.html" %}
{% block title %}Set password{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<nav><a href="{{ base }}/">Home</a> / <a href="{{ base }}/data/{{ admin.slug }}">{{ admin.title }}</a></nav>
<div class="top"><h1>Set a password for “{{ label }}”</h1></div>
<form class="panel pad" method="post">
<div class="field"><label for="password">New password</label>
<input type="password" id="password" name="password" autocomplete="new-password" required{% if error %} aria-invalid="true" aria-describedby="error"{% endif %}>
{% if error %}<p class="error" id="error" role="alert">{{ error }}</p>{% endif %}
<p class="help">This logs the user out everywhere.</p></div>
<div class="row"><button>Set password</button>
<a href="{{ base }}/data/{{ admin.slug }}/edit?id={{ key }}">Cancel</a></div>
</form>
{% endblock %}
""",
"login.html": """{% extends "base.html" %}
{% block title %}Log in{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<div class="top"><h1>{{ site }} admin</h1></div>
{% if insecure %}<p class="note">Some browsers can't log in over plain HTTP. If this page comes back, restart the server with <code>RANGO_DEBUG=1</code>.</p>{% endif %}
{% if error %}<p class="note bad" role="alert">{{ error }}</p>{% endif %}
<form class="panel pad" method="post">
<div class="field"><label for="username">Username</label>
<input id="username" name="username" value="{{ username }}" autocomplete="username" autocapitalize="none" required></div>
<div class="field"><label for="password">Password</label>
<input type="password" id="password" name="password" autocomplete="current-password" required></div>
<button>Log in</button>
</form>
{% endblock %}
""",
"error.html": """{% extends "base.html" %}
{% block title %}Error{% endblock %}
{% block main %} class="narrow"{% endblock %}
{% block content %}
<h1>{{ detail }}</h1>
<p><a href="{{ base }}/">Go to the start page</a></p>
{% endblock %}
""",
}

_environment = Environment(
    loader=DictLoader(_TEMPLATES), autoescape=True, undefined=StrictUndefined,
    trim_blocks=True,
)


def render(name: str, **values) -> str:
    return _environment.get_template(name).render(style=STYLE, **values)
