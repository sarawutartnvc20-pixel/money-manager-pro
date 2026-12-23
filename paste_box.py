"""
paste_box.py — กล่องวางรูปสลิปด้วย Ctrl+V (หรือกดปุ่มวางจากคลิปบอร์ด)
ใช้ st.components.v2 (ในตัว Streamlit >= 1.57) ทำงานบน DOM หลักโดยตรง ไม่มีปัญหา iframe block clipboard
"""
from __future__ import annotations

import base64
import io

import streamlit as st

MAX_BYTES = 10 * 1024 * 1024


class PastedSlip(io.BytesIO):
    """จำลอง UploadedFile จาก bytes รูปที่วางผ่าน Ctrl+V"""

    def __init__(self, data: bytes, name: str = "pasted_slip.png", mime: str = "image/png"):
        super().__init__(data)
        self.name = name
        self.type = mime
        self.size = len(data)

    def getvalue(self) -> bytes:
        return super().getvalue()


_CSS = """
.mm-paste-wrap {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  border: 1.5px dashed #94a3b8; border-radius: 10px; background: #f8fafc;
  padding: 7px 10px; margin-top: 6px; cursor: pointer; outline: none;
  font-family: 'Noto Sans Thai', 'Kanit', system-ui, sans-serif;
  transition: border-color .15s ease, background .15s ease, box-shadow .15s ease;
}
.mm-paste-wrap:hover, .mm-paste-wrap.active {
  border-color: var(--accent, #16a34a);
  background: var(--accent-soft, #ecfdf3);
}
.mm-paste-wrap.active {
  box-shadow: 0 0 0 2px var(--accent-ring, rgba(22, 163, 74, .18));
}
.mm-paste-wrap .txt {
  font-size: .82rem; color: #334155; line-height: 1.3;
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
}
.mm-paste-wrap .kbd {
  background: #fff; border: 1px solid #cbd5e1; border-bottom-width: 2px;
  border-radius: 5px; padding: 0 5px; font-size: .74rem; font-weight: 700; color: #0f172a;
}
.mm-paste-wrap .btn {
  border: 1px solid var(--accent, #16a34a); background: #fff; color: var(--accent, #16a34a);
  border-radius: 7px; padding: 3px 9px; font-size: .78rem; font-weight: 600; cursor: pointer;
  white-space: nowrap; flex: 0 0 auto;
}
.mm-paste-wrap .btn:hover { background: var(--accent, #16a34a); color: #fff; }
.mm-paste-wrap .hint { font-size: .74rem; color: #64748b; width: 100%; margin-top: 1px; }
"""

_JS = """
export default function(component) {
  const { data, setTriggerValue, parentElement } = component;
  const slot = (data && data.slot) || 'in';
  const isDefault = Boolean(data && data.isDefault);
  const label = (data && data.label) || 'วางสลิปที่นี่';
  const color = (data && data.color) || '#16a34a';
  const soft = (data && data.soft) || '#ecfdf3';
  const ring = (data && data.ring) || 'rgba(22,163,74,.18)';

  window.__mmPasteState = window.__mmPasteState || { activeSlot: 'in', handlers: {}, slots: new Set() };
  const S = window.__mmPasteState;
  S.slots.add(slot);
  if (isDefault && !S.handlers[S.activeSlot]) {
    S.activeSlot = slot;
  }

  const wrap = document.createElement('div');
  wrap.className = 'mm-paste-wrap';
  wrap.tabIndex = 0;
  wrap.style.setProperty('--accent', color);
  wrap.style.setProperty('--accent-soft', soft);
  wrap.style.setProperty('--accent-ring', ring);
  const txt = document.createElement('div');
  txt.className = 'txt';
  const lblSpan = document.createElement('span');
  lblSpan.textContent = '📋 ' + label;
  const kbd = document.createElement('span');
  kbd.className = 'kbd';
  kbd.textContent = 'Ctrl+V';
  txt.appendChild(lblSpan);
  txt.appendChild(kbd);
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn';
  btn.textContent = 'วางรูป';
  wrap.appendChild(txt);
  wrap.appendChild(btn);
  const oldWrap = parentElement.querySelector('.mm-paste-wrap');
  if (oldWrap) oldWrap.remove();
  parentElement.appendChild(wrap);

  const syncActive = () => {
    wrap.classList.toggle('active', S.activeSlot === slot);
  };
  syncActive();

  const setActive = () => {
    S.activeSlot = slot;
    Object.values(S.refreshers || {}).forEach((fn) => fn());
  };
  S.refreshers = S.refreshers || {};
  S.refreshers[slot] = syncActive;

  const sendBlob = (blob, nameHint) => {
    if (!blob || !blob.type || !blob.type.startsWith('image/')) return;
    const reader = new FileReader();
    reader.onload = () => {
      const url = String(reader.result || '');
      const idx = url.indexOf(',');
      if (idx === -1) return;
      const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg').replace(/[^a-z0-9]/gi, '');
      setTriggerValue('paste', {
        slot,
        b64: url.slice(idx + 1),
        mime: blob.type,
        name: nameHint || ('pasted_' + slot + '_' + Date.now() + '.' + (ext || 'png')),
        ts: Date.now() + '-' + Math.random().toString(36).slice(2, 8),
      });
    };
    reader.readAsDataURL(blob);
  };

  const handlePaste = (e) => {
    const t = e.target;
    const tag = t && t.tagName ? t.tagName.toUpperCase() : '';
    const isTyping = (tag === 'INPUT' && t.type !== 'file') || tag === 'TEXTAREA' || (t && t.isContentEditable);
    if (isTyping) return;
    const dt = e.clipboardData;
    if (!dt || !dt.items) return;
    const imgItem = Array.from(dt.items).find((it) => it.kind === 'file' && it.type.startsWith('image/'));
    if (!imgItem) return;

    const focusedHere = parentElement.contains(document.activeElement) || wrap === document.activeElement;
    if (!focusedHere && S.activeSlot !== slot) return;

    e.preventDefault();
    setActive();
    const f = imgItem.getAsFile();
    sendBlob(f, f && f.name ? f.name : '');
  };

  if (S.handlers[slot]) {
    document.removeEventListener('paste', S.handlers[slot]);
  }
  S.handlers[slot] = handlePaste;
  document.addEventListener('paste', handlePaste);

  wrap.addEventListener('click', (e) => {
    setActive();
    if (e.target !== btn) wrap.focus();
  });
  wrap.addEventListener('focus', setActive);

  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    setActive();
    try {
      if (!navigator.clipboard || !navigator.clipboard.read) {
        wrap.focus();
        btn.textContent = 'กด Ctrl+V';
        setTimeout(() => { btn.textContent = 'วางรูป'; }, 1600);
        return;
      }
      const items = await navigator.clipboard.read();
      let found = false;
      for (const item of items) {
        const mime = item.types.find((tp) => tp.startsWith('image/'));
        if (mime) {
          const blob = await item.getType(mime);
          sendBlob(blob, '');
          found = true;
          break;
        }
      }
      if (!found) {
        btn.textContent = 'ไม่พบรูป';
        setTimeout(() => { btn.textContent = 'วางรูป'; }, 1600);
      }
    } catch (_err) {
      wrap.focus();
      btn.textContent = 'กด Ctrl+V';
      setTimeout(() => { btn.textContent = 'วางรูป'; }, 1600);
    }
  });

  return () => {
    if (S.handlers[slot] === handlePaste) {
      document.removeEventListener('paste', handlePaste);
      delete S.handlers[slot];
    }
    if (S.refreshers && S.refreshers[slot] === syncActive) {
      delete S.refreshers[slot];
    }
    if (S.activeSlot === slot && slot !== 'in') {
      S.activeSlot = 'in';
      if (S.refreshers && S.refreshers['in']) S.refreshers['in']();
    }
  };
}
"""

_RENDERER = None


def _get_renderer():
    global _RENDERER
    if _RENDERER is None and hasattr(st.components, "v2"):
        _RENDERER = st.components.v2.component(
            "mm_slip_paste_box",
            css=_CSS,
            js=_JS,
            isolate_styles=True,
        )
    return _RENDERER


def is_supported() -> bool:
    return hasattr(st.components, "v2")


def render_paste_box(
    slot: str,
    key: str,
    label: str = "กดวางสลิปที่นี่",
    is_default: bool = False,
    variant: str = "in",
) -> PastedSlip | None:
    """
    แสดงกล่อง Ctrl+V และปุ่ม 'วางรูปจากคลิปบอร์ด'
    คืนค่า PastedSlip ใหม่เมื่อมีการวางรูป (dedup ด้วย ts ไม่คืนซ้ำเมื่อ rerun)
    """
    renderer = _get_renderer()
    if renderer is None:
        return None
    if variant == "out":
        color, soft, ring = "#dc2626", "#fef2f2", "rgba(220,38,38,.18)"
    else:
        color, soft, ring = "#16a34a", "#ecfdf3", "rgba(22,163,74,.18)"

    result = renderer(
        key=key,
        data={"slot": slot, "label": label, "isDefault": is_default,
              "color": color, "soft": soft, "ring": ring},
        on_paste_change=lambda: None,
    )
    payload = getattr(result, "paste", None)
    if not isinstance(payload, dict):
        return None
    ts = str(payload.get("ts", ""))
    seen_key = f"_mm_last_paste_{key}"
    if not ts or st.session_state.get(seen_key) == ts:
        return None
    st.session_state[seen_key] = ts

    b64 = str(payload.get("b64", ""))
    mime = str(payload.get("mime", "image/png"))
    if not b64 or not mime.startswith("image/"):
        return None
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return None
    if not raw or len(raw) > MAX_BYTES:
        return None
    name = str(payload.get("name", "") or f"pasted_{slot}.png")[:80]
    return PastedSlip(raw, name=name, mime=mime)
