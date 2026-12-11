"""Build a standalone CAD-review questionnaire from a case manifest and figures."""

import argparse
from base64 import b64encode
from html import escape
import json
from pathlib import Path
import re


TEMPLATE = Path(__file__).with_name("manual_review.template.html")
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
IMAGE_TYPES = {
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".webp": ("image/webp", b"RIFF"),
}
DEFAULT_INTRO = "请按当时的做法选主要原因。记得具体依据的，可以在最后补一句。"


def field(data, name, where):
    if not isinstance(data, dict):
        raise ValueError(f"{where} must be an object")
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}.{name} must be non-empty text")
    return value.strip()


def list_field(data, name, where, minimum=0):
    value = data.get(name)
    if not isinstance(value, list) or len(value) < minimum:
        raise ValueError(f"{where}.{name} must be a list with at least {minimum} entries")
    return value


def figure_html(item, directory, where):
    path = directory / field(item, "image", where)
    content = path.read_bytes()
    image_type = IMAGE_TYPES.get(path.suffix.lower())
    if not image_type or not content.startswith(image_type[1]) or (
            path.suffix.lower() == ".webp" and content[8:12] != b"WEBP"):
        raise ValueError(f"{where}.image must be a PNG, JPEG or WebP: {path}")
    uri = f"data:{image_type[0]};base64,{b64encode(content).decode('ascii')}"
    alt = escape(field(item, "alt", where))
    caption = escape(field(item, "caption", where))
    return f'<figure><img src="{uri}" alt="{alt}"><figcaption>{caption}</figcaption></figure>'


def question_html(row, index, directory, seen):
    where = f"questions[{index - 1}]"
    identifier = field(row, "id", where)
    if not ID_PATTERN.fullmatch(identifier) or identifier in seen or identifier in {"note", "reviewer"}:
        raise ValueError(f"{where}.id must be unique and must not be note or reviewer")
    seen.add(identifier)
    topic = escape(field(row, "topic", where))
    prompt = escape(field(row, "prompt", where))
    facts = "".join(f"<strong>{escape(part)}</strong>" if i % 2 else escape(part)
                    for i, part in enumerate(field(row, "facts", where).split("**")))
    figures = "\n".join(figure_html(item, directory, f"{where}.figures[{i}]")
                        for i, item in enumerate(list_field(row, "figures", where, 1)))
    choices = list_field(row, "options", where, 2)
    if any(not isinstance(label, str) or not label.strip() for label in choices):
        raise ValueError(f"{where}.options must contain non-empty text")
    choices = [label.strip() for label in choices]
    if len(set(choices)) != len(choices):
        raise ValueError(f"{where}.options contains a duplicate")
    radios = "\n".join(
        f'<label class="option"><input type="radio" name="question-{identifier}" value="{escape(label)}">'
        f'{escape(label)}</label>' for label in choices
    )
    return f"""<div class="question">
<fieldset data-topic="{topic}">
  <legend>{index}. {prompt}</legend>
  <p class="facts">{facts}</p>
  <details><summary>看这道题的对照图</summary>{figures}</details>
  <div class="options">{radios}</div>
</fieldset>
</div>"""


def build(manifest, output):
    manifest = Path(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    case_id = field(data, "case_id", "case")
    if not ID_PATTERN.fullmatch(case_id) or case_id == "left-panel-01":
        raise ValueError("case_id must be an ASCII identifier distinct from the original sample")
    title = field(data, "title", "case")
    questions = list_field(data, "questions", "case")
    intro = (field(data, "intro", "case") if "intro" in data or not questions else DEFAULT_INTRO)
    seen = set()
    rows = "\n".join(question_html(q, number, manifest.parent, seen)
                     for number, q in enumerate(questions, 1))
    values = {
        "CASE_ID": escape(case_id), "TITLE": escape(title), "INTRO": escape(intro),
        "QUESTIONS": rows, "FORM_HIDDEN": "" if questions else " hidden",
    }
    template = TEMPLATE.read_text(encoding="utf-8")
    result = re.sub(r"@@([A-Z_]+)@@", lambda match: values[match[1]], template)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(result, encoding="utf-8")
    print(f"{len(questions)} questions → {output.resolve()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.manifest, args.output)
