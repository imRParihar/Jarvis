(function (A) {
  const W = window;
  const D = document;
  const MAXNAME = 140;
  const INTERACTIVE_ROLES = new Set(["button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "menuitemcheckbox",
    "menuitemradio", "option", "combobox", "textbox", "searchbox", "slider", "spinbutton", "treeitem", "gridcell"]);
  const BLOCK = new Set(["DIV", "P", "UL", "OL", "LI", "TABLE", "TBODY", "THEAD", "TR", "TD", "TH", "SECTION", "ARTICLE", "HEADER",
    "FOOTER", "NAV", "MAIN", "ASIDE", "FORM", "H1", "H2", "H3", "H4", "H5", "H6", "DL", "DT", "DD", "PRE", "BLOCKQUOTE", "FIGURE",
    "FIELDSET", "DETAILS", "DIALOG"]);
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG", "PATH", "META", "LINK", "HEAD", "IFRAME", "OBJECT", "EMBED"]);
  const INTERACTIVE_SEL = "a[href],button,input,select,textarea,summary,[role],[contenteditable],[tabindex],[onclick]";

  if (!W.__jrv) W.__jrv = { n: 0, byRef: new Map(), byEl: new WeakMap(), href: location.href };
  const S = W.__jrv;
  if (S.href !== location.href) { S.href = location.href; }

  const clean = (s, n) => (s || "").replace(/\s+/g, " ").trim().slice(0, n || MAXNAME);

  function refOf(el) {
    let r = S.byEl.get(el);
    if (!r) { r = ++S.n; S.byEl.set(el, r); S.byRef.set(r, new WeakRef(el)); }
    return r;
  }

  function get(ref) {
    const w = S.byRef.get(Number(ref));
    const el = w && w.deref();
    return el && el.isConnected ? el : null;
  }

  function roleOf(el, style) {
    const t = el.tagName;
    const ar = (el.getAttribute("role") || "").toLowerCase();
    if (ar && INTERACTIVE_ROLES.has(ar)) return ar === "searchbox" ? "searchbox" : ar;
    if (t === "A" && el.hasAttribute("href")) return "link";
    if (t === "BUTTON" || t === "SUMMARY") return "button";
    if (t === "INPUT") {
      const ty = (el.type || "text").toLowerCase();
      if (ty === "hidden") return null;
      if (["button", "submit", "reset", "image", "color"].includes(ty)) return "button";
      if (ty === "checkbox") return "checkbox";
      if (ty === "radio") return "radio";
      if (ty === "range") return "slider";
      if (ty === "file") return "file";
      return ty === "search" ? "searchbox" : "textbox";
    }
    if (t === "TEXTAREA") return "textbox";
    if (t === "SELECT") return "combobox";
    if (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable)) return "textbox";
    if (/^H[1-6]$/.test(t) || ar === "heading") return "heading";
    if (el.hasAttribute("onclick")) return "clickable";
    if (t === "LABEL" && (el.control || el.querySelector("input,select,textarea"))) return null;
    if (style && style.cursor === "pointer" && el.parentElement) {
      const ps = getComputedStyle(el.parentElement);
      if (ps.cursor !== "pointer") return "clickable";
    }
    return null;
  }

  function textOfIds(ids) {
    return ids.split(/\s+/).map(id => { const x = D.getElementById(id); return x ? (x.innerText || x.textContent || "") : ""; }).join(" ");
  }

  function nameOf(el, role) {
    let n = el.getAttribute("aria-label") || "";
    if (!n && el.getAttribute("aria-labelledby")) n = textOfIds(el.getAttribute("aria-labelledby"));
    if (!n && el.labels && el.labels.length) n = Array.from(el.labels).map(l => l.innerText).join(" ");
    if (!n && ["textbox", "searchbox", "combobox"].includes(role)) n = el.getAttribute("placeholder") || el.getAttribute("title") || el.getAttribute("name") || "";
    if (!n && el.tagName === "INPUT" && ["button", "submit", "reset"].includes(el.type)) n = el.value;
    if (!n && role !== "textbox") n = el.innerText || el.textContent || "";
    if (!n) { const img = el.querySelector && el.querySelector("img[alt]"); if (img) n = img.alt; }
    if (!n) n = el.getAttribute("title") || el.getAttribute("data-tooltip") || "";
    if (!n && el.querySelector) { const t = el.querySelector("[title],[aria-label]"); if (t) n = t.getAttribute("aria-label") || t.getAttribute("title"); }
    if (!n && el.querySelector) { const u = el.querySelector("svg title"); if (u) n = u.textContent; }
    return clean(n);
  }

  function visible(el, style) {
    if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
    if (parseFloat(style.opacity) === 0 && style.pointerEvents === "none") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0 || style.display === "contents";
  }

  function hrefShort(el) {
    try {
      const u = new URL(el.href, location.href);
      if (u.protocol === "javascript:") return "";
      return (u.host === location.host ? "" : u.host.replace(/^www\./, "")) + (u.pathname + u.search).slice(0, 60);
    } catch (e) { return ""; }
  }

  function sensitive(el) {
    const ty = (el.type || "").toLowerCase();
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    const nm = ((el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("aria-label") || "") + " " + (el.placeholder || "")).toLowerCase();
    if (ty === "password") return "password";
    if (/cc-(number|csc|exp)|one-time-code|current-password|new-password/.test(ac)) return ac;
    if (/\b(cvv|cvc|card ?number|cardnumber|ssn|social security|otp|passcode|security code)\b/.test(nm)) return "secret field";
    return "";
  }

  function describe(el) {
    const style = getComputedStyle(el);
    const role = roleOf(el, style) || el.tagName.toLowerCase();
    const form = el.form || el.closest("form");
    const d = { ref: refOf(el), role, name: nameOf(el, role), tag: el.tagName.toLowerCase(), type: (el.type || "").toLowerCase(),
      sensitive: sensitive(el), editable: !!el.isContentEditable, href: el.href ? hrefShort(el) : "",
      in_form: !!form, form_has_password: !!(form && form.querySelector("input[type=password]")),
      search: (el.type === "search" || (el.getAttribute("role") || "") === "searchbox" || /search|query|\bq\b/i.test((el.name || "") + " " + (el.getAttribute("aria-label") || "") + " " + (el.placeholder || ""))),
      disabled: !!el.disabled || el.getAttribute("aria-disabled") === "true", host: location.host };
    if (form) {
      const sub = form.querySelector("button[type=submit],input[type=submit],button:not([type])");
      if (sub) d.submit_label = nameOf(sub, "button");
    }
    return d;
  }

  function snapshot() {
    const all = !!A.all;
    const max = A.max || (all ? 16000 : 5000);
    const H = W.innerHeight;
    const lines = [];
    let size = 0, above = 0, below = 0, truncated = false, lastText = "";
    const push = s => {
      if (truncated) return;
      if (size + s.length > max) { truncated = true; return; }
      lines.push(s); size += s.length + 1;
    };
    const VW = W.innerWidth;
    const inView = r => (r.right > 0 && r.left < VW || r.width === 0) && (all || (r.bottom > 0 && r.top < H * 1.05));

    function emitText(t) {
      t = clean(t, 240);
      if (t && t !== lastText && /[\p{L}\p{N}]/u.test(t)) { push(t); lastText = t; }
    }

    function walk(el, suppress) {
      if (truncated || SKIP.has(el.tagName) || el.__jrvSkip) return;
      if (el.getAttribute("aria-hidden") === "true") return;
      const style = getComputedStyle(el);
      if (!visible(el, style)) return;
      const r = el.getBoundingClientRect();
      const role = roleOf(el, style);
      if (role && role !== "heading") {
        if (!inView(r)) { if (r.right <= 0 || r.left >= VW) {} else if (r.bottom <= -40) above++; else below++; }
        else if (!((role === "link" || role === "clickable") && !nameOf(el, role))) {
          const ref = refOf(el);
          let line = `[${ref}] ${role} "${nameOf(el, role)}"`;
          if (role === "link") { const h = hrefShort(el); if (h) line += ` → ${h}`; }
          if (el.isContentEditable || el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && ["textbox", "searchbox", "combobox"].includes(role))) line += ` = "${clean(el.isContentEditable ? el.innerText : el.value, 80)}"`;
          if (role === "combobox" && el.tagName === "SELECT") line += ` = "${clean(el.selectedOptions[0] ? el.selectedOptions[0].text : "", 60)}"`;
          if (el.checked || el.getAttribute("aria-checked") === "true" || el.getAttribute("aria-selected") === "true") line += " (selected)";
          if (el.getAttribute("aria-expanded") === "true") line += " (expanded)";
          if (el.disabled || el.getAttribute("aria-disabled") === "true") line += " (disabled)";
          if (sensitive(el)) line += ` (${sensitive(el)} — user types this)`;
          push(line);
        }
        if (el.querySelector(INTERACTIVE_SEL) || el.shadowRoot) for (const c of kids(el)) walk(c, true);
        return;
      }
      if (role === "heading" && !el.querySelector(INTERACTIVE_SEL)) {
        if (inView(r)) push("#".repeat(Number((el.tagName.match(/\d/) || ["2"])[0])) + " " + clean(el.innerText, 120));
        return;
      }
      const kidsList = kids(el);
      const leaf = !suppress && kidsList.every(c => !BLOCK.has(c.tagName)) && !el.querySelector(INTERACTIVE_SEL) && !el.shadowRoot;
      if (leaf) {
        if (inView(r) && el.innerText) emitText(el.innerText);
        return;
      }
      if (!suppress && inView(r)) {
        let own = "";
        for (const n of el.childNodes) if (n.nodeType === 3) own += n.textContent;
        if (own.trim()) emitText(own);
      }
      for (const c of kidsList) walk(c, suppress);
    }

    function kids(el) {
      const out = [];
      if (el.shadowRoot) out.push(...el.shadowRoot.children);
      out.push(...el.children);
      return out;
    }

    const dialogs = Array.from(D.querySelectorAll("dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]"))
      .filter(d => d.getAttribute("aria-hidden") !== "true" && visible(d, getComputedStyle(d)) && d.getBoundingClientRect().height > 20);
    const dialog = dialogs[dialogs.length - 1];
    if (dialog) { push("## Dialog"); walk(dialog, false); push("## Page behind the dialog"); dialog.__jrvSkip = true; }
    if (D.body) walk(D.body, false);
    if (dialog) delete dialog.__jrvSkip;
    const scroller = D.scrollingElement || D.documentElement;
    const head = [`Page: ${clean(D.title, 200)}`, `URL: ${location.href.slice(0, 300)}`,
      `Scroll: ${Math.round(scroller.scrollTop)} of ${Math.round(scroller.scrollHeight)}px (viewport ${H}px)` +
      (all ? "" : ` — visible area only${below ? `; ${below} more controls below` : ""}${above ? `; ${above} above` : ""}`)];
    if (dialog) head.push("A dialog/modal is open.");
    if (truncated) lines.push(`… (truncated at ${max} chars; use find or scroll)`);
    return head.join("\n") + "\n---\n" + lines.join("\n");
  }

  function fire(el, type, extra) {
    const r = el.getBoundingClientRect();
    const o = Object.assign({ bubbles: true, cancelable: true, composed: true, view: W, clientX: r.left + r.width / 2,
      clientY: r.top + r.height / 2, button: 0, buttons: 1 }, extra || {});
    const C = type.startsWith("pointer") ? PointerEvent : MouseEvent;
    return el.dispatchEvent(new C(type, o));
  }

  function key(el, k) {
    const codes = { Enter: 13, Escape: 27, Tab: 9, ArrowDown: 40, ArrowUp: 38, ArrowLeft: 37, ArrowRight: 39, Backspace: 8, Space: 32 };
    const o = { key: k === "Space" ? " " : k, code: k === "Space" ? "Space" : k, keyCode: codes[k] || 0, which: codes[k] || 0, bubbles: true, cancelable: true, composed: true };
    const ok = el.dispatchEvent(new KeyboardEvent("keydown", o));
    if (k === "Enter" || k === "Space") el.dispatchEvent(new KeyboardEvent("keypress", o));
    el.dispatchEvent(new KeyboardEvent("keyup", o));
    return ok;
  }

  function setValue(el, v) {
    let p = Object.getPrototypeOf(el), desc;
    while (p && !(desc = Object.getOwnPropertyDescriptor(p, "value"))) p = Object.getPrototypeOf(p);
    if (desc && desc.set) desc.set.call(el, v); else el.value = v;
  }

  function scrollerAt(x, y) {
    let el = D.elementFromPoint(x, y);
    while (el && el !== D.body && el !== D.documentElement) {
      const s = getComputedStyle(el);
      if (/(auto|scroll|overlay)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 20) return el;
      el = el.parentElement;
    }
    return null;
  }

  function mainMedia() {
    let best = null, area = -1;
    for (const m of D.querySelectorAll("video,audio")) {
      const r = m.getBoundingClientRect();
      const a = r.width * r.height + (m.paused ? 0 : 1e9);
      if (a > area) { best = m; area = a; }
    }
    return best;
  }

  function mediaState(m) {
    if (!m) return null;
    return { paused: m.paused, time: Math.round(m.currentTime), duration: isFinite(m.duration) ? Math.round(m.duration) : null,
      muted: m.muted, volume: Math.round(m.volume * 100), ad: !!D.querySelector(".ad-showing,.ad-interrupting") };
  }

  function findButton(sels, words) {
    for (const sel of sels) {
      for (const e of D.querySelectorAll(sel)) if (visible(e, getComputedStyle(e)) && e.getBoundingClientRect().width > 0) return e;
    }
    const cands = Array.from(D.querySelectorAll("button,[role=button],a")).filter(e => visible(e, getComputedStyle(e)) && e.getBoundingClientRect().width > 0);
    return cands.find(e => words.test(nameOf(e, "button"))) || null;
  }

  const act = A.act;
  if (act === "media") {
    const op = A.op || "status";
    const m = mainMedia();
    if (op === "skip_ad") {
      const b = findButton([".ytp-skip-ad-button", ".ytp-ad-skip-button-modern", ".ytp-ad-skip-button", "button[id^=skip-button]"], /^skip( ads?)?$|skip ad/i);
      if (!b) return JSON.stringify({ ok: false, error: mediaState(m) && mediaState(m).ad ? "An ad is playing but there's no Skip button yet — it usually appears after about 5 seconds." : "No ad with a Skip button right now." });
      return JSON.stringify({ ok: true, ref: refOf(b), name: nameOf(b, "button") });
    }
    if (op === "next" || op === "previous") {
      const b = op === "next" ? findButton([".ytp-next-button"], /^next\b|next (track|song|video|episode)|skip to next/i)
        : findButton([".ytp-prev-button"], /^previous\b|previous (track|song|video)/i);
      if (!b) return JSON.stringify({ ok: false, error: `No ${op} button on this page.` });
      return JSON.stringify({ ok: true, ref: refOf(b), name: nameOf(b, "button") });
    }
    if (!m) return JSON.stringify({ ok: false, error: "No video or audio on this page." });
    if (op === "play" || (op === "toggle" && m.paused)) { const pr = m.play(); if (pr && pr.catch) pr.catch(() => {}); }
    else if (op === "pause" || op === "toggle") m.pause();
    else if (op === "mute") m.muted = true;
    else if (op === "unmute") m.muted = false;
    else if (op === "volume") { m.muted = false; m.volume = Math.max(0, Math.min(1, Number(A.value || 50) / 100)); }
    else if (op === "seek") m.currentTime = Math.max(0, Number(A.value || 0));
    return JSON.stringify({ ok: true, ref: refOf(m), state: mediaState(m) });
  }
  if (act === "snapshot") return snapshot();
  if (act === "text") {
    const root = D.querySelector("main,article,[role=main]") || D.body;
    const t = (root ? root.innerText : "").replace(/\n{3,}/g, "\n\n");
    return `Page: ${clean(D.title, 200)}\nURL: ${location.href.slice(0, 300)}\n---\n` + t.slice(0, A.max || 20000);
  }
  if (act === "find") {
    const q = String(A.text || "").toLowerCase();
    const out = [];
    const tw = D.createTreeWalker(D.body, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = tw.nextNode()) && out.length < 15) {
      const t = n.textContent;
      const i = t.toLowerCase().indexOf(q);
      if (i < 0 || !n.parentElement) continue;
      const pe = n.parentElement;
      const st = getComputedStyle(pe);
      if (!visible(pe, st)) continue;
      const target = pe.closest("a[href],button,[role=button],[role=link],[role=option],[role=menuitem],[role=tab],label,li,tr") || pe;
      const r = target.getBoundingClientRect();
      out.push(`[${refOf(target)}] ${roleOf(target, getComputedStyle(target)) || target.tagName.toLowerCase()}: …${clean(t.slice(Math.max(0, i - 60), i + q.length + 80), 200)}…${r.top < 0 || r.top > W.innerHeight ? " (off-screen)" : ""}`);
    }
    return out.length ? out.join("\n") : `No visible text matching “${A.text}”.`;
  }
  if (act === "info") {
    const el = get(A.ref);
    return el ? JSON.stringify(describe(el)) : JSON.stringify({ error: "stale" });
  }
  if (act === "focused_info") {
    const el = D.activeElement && D.activeElement !== D.body ? D.activeElement : null;
    return el ? JSON.stringify(describe(el)) : JSON.stringify({ role: "page", name: "", host: location.host });
  }
  if (act === "scroll") {
    if (A.ref) {
      const el = get(A.ref);
      if (!el) return JSON.stringify({ ok: false, error: `No element [${A.ref}] on the page any more — read the page again.` });
      el.scrollIntoView({ block: "center" });
      return JSON.stringify({ ok: true });
    }
    const dir = A.direction || "down";
    const target = scrollerAt(W.innerWidth / 2, W.innerHeight / 2) || D.scrollingElement || D.documentElement;
    const h = (target === D.scrollingElement || target === D.documentElement) ? W.innerHeight : target.clientHeight;
    const before = target.scrollTop;
    if (dir === "top") target.scrollTop = 0;
    else if (dir === "bottom") target.scrollTop = target.scrollHeight;
    else target.scrollBy({ top: (dir === "up" ? -1 : 1) * h * 0.8 * (A.amount || 1), behavior: "instant" });
    return JSON.stringify({ ok: true, moved: Math.round(target.scrollTop - before) });
  }
  if (act === "key") {
    const el = (A.ref && get(A.ref)) || D.activeElement || D.body;
    key(el, A.key || "Enter");
    return JSON.stringify({ ok: true });
  }
  if (act === "rect") {
    const el = get(A.ref);
    if (!el) return JSON.stringify({ error: "stale" });
    el.scrollIntoView({ block: "center" });
    const r = el.getBoundingClientRect();
    const zoom = W.outerWidth && W.innerWidth ? Math.min(5, Math.max(0.25, W.outerWidth / W.innerWidth)) : 1;
    return JSON.stringify({ x: W.screenX + (r.left + r.width / 2) * zoom, y: W.screenY + (W.outerHeight - W.innerHeight * zoom) + (r.top + r.height / 2) * zoom });
  }

  const el = get(A.ref);
  if (!el) return JSON.stringify({ ok: false, error: `No element [${A.ref}] on the page any more — read the page again for fresh refs.` });
  el.scrollIntoView({ block: "center", inline: "nearest" });
  const d = describe(el);

  if (act === "click") {
    if (d.disabled) return JSON.stringify({ ok: false, error: `“${d.name}” is disabled.` });
    const r = el.getBoundingClientRect();
    const top = D.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    let covered = "";
    if (top && top !== el && !el.contains(top) && !top.contains(el)) covered = clean(top.innerText || top.getAttribute("aria-label") || top.tagName, 80);
    fire(el, "pointerover"); fire(el, "mouseover");
    fire(el, "pointerdown"); fire(el, "mousedown");
    if (el.focus) el.focus({ preventScroll: true });
    fire(el, "pointerup"); fire(el, "mouseup");
    if (typeof el.click === "function") el.click(); else fire(el, "click");
    return JSON.stringify({ ok: true, clicked: `${d.role} “${d.name}”`, covered });
  }
  if (act === "type") {
    if (d.sensitive) return JSON.stringify({ ok: false, error: "That field is for a password, card number or code — the user must type it." });
    el.focus();
    const text = String(A.text || "");
    if (el.isContentEditable) {
      if (A.clear !== false) { const sel = W.getSelection(); const rg = D.createRange(); rg.selectNodeContents(el); sel.removeAllRanges(); sel.addRange(rg); }
      if (!D.execCommand("insertText", false, text)) el.textContent = (A.clear !== false ? "" : el.textContent) + text;
    } else if ("value" in el) {
      setValue(el, A.clear !== false ? text : el.value + text);
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      return JSON.stringify({ ok: false, error: `[${A.ref}] isn't a text field.` });
    }
    let submitted = false;
    if (A.submit) {
      const notHandled = key(el, "Enter");
      const form = el.form;
      if (notHandled && form && !el.isContentEditable && el.tagName !== "TEXTAREA") {
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
      }
      submitted = true;
    }
    return JSON.stringify({ ok: true, value: clean(el.isContentEditable ? el.innerText : el.value, 200), submitted });
  }
  if (act === "select") {
    if (el.tagName !== "SELECT") return JSON.stringify({ ok: false, error: `[${A.ref}] isn't a dropdown (<select>). Click it, then click the option.` });
    const want = String(A.value || "").toLowerCase();
    const opt = Array.from(el.options).find(o => o.value.toLowerCase() === want || o.text.trim().toLowerCase() === want) ||
      Array.from(el.options).find(o => o.text.toLowerCase().includes(want));
    if (!opt) return JSON.stringify({ ok: false, error: "No such option. Options: " + Array.from(el.options).map(o => o.text.trim()).slice(0, 40).join(" | ") });
    setValue(el, opt.value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return JSON.stringify({ ok: true, selected: opt.text.trim() });
  }
  if (act === "check") {
    const want = A.checked !== false;
    const now = el.checked !== undefined ? el.checked : el.getAttribute("aria-checked") === "true";
    if (now !== want) el.click();
    return JSON.stringify({ ok: true, checked: el.checked !== undefined ? el.checked : el.getAttribute("aria-checked") === "true" });
  }
  return JSON.stringify({ ok: false, error: "unknown action " + act });
})(__ARGS__)
