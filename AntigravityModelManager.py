# -*- coding: utf-8 -*-
"""
Antigravity 自定义模型管理（GUI 版，纯标准库 tkinter）

功能：
  - 查看 / 添加 / 移除 custom_models.json 里的模型
  - 从 API 拉取模型列表，多选批量添加；支持 openai / responses / anthropic / google 四种协议
  - 测试连接与测试模型生成（发一条极短消息，显示耗时和回复片段）
  - 给新模型或已有模型设置上下文大小 contextWindow / 最大输出 maxOutputTokens
  - 更换已有模型的 API 链接和密钥；添加新模型时也可指定不同的链接和密钥

说明：
  - 运行前请完全退出 Antigravity（包括托盘），否则退出时可能覆盖配置。
  - 配置里的密钥是加密存的，本工具读不出原密钥；拉取模型时请手动填密钥。
  - 新填的密钥先以明文写入并标记 encrypted=false，Antigravity 下次启动会自动加密。
  - 协议下拉框决定新模型的 apiFormat；常用服务商可选预设自动填链接和协议。
  - 每次写入前自动备份 custom_models.json.bak-时间戳。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

APP_VERSION = "1.1.0"

CONFIG_PATH = Path(os.environ.get(
    "ANTIGRAVITY_CUSTOM_MODELS",
    Path.home() / ".gemini" / "antigravity" / "custom_models.json",
))


# ---------- 配置读写 ----------
def load_config(path=CONFIG_PATH):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data.get("models"), list):
        raise ValueError("配置文件里没有 models 数组")
    return data


def save_config(data, path=CONFIG_PATH):
    path = Path(path)
    backup = path.with_name(path.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    if path.exists():
        shutil.copy2(path, backup)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    json.loads(text)  # 写入前校验
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return backup


def antigravity_running():
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe"],
                capture_output=True, text=True, timeout=10,
            ).stdout
            return "Antigravity.exe" in out
        out = subprocess.run(["pgrep", "-f", "Antigravity"],
                             capture_output=True, text=True, timeout=10).stdout
        return bool(out.strip())
    except Exception:
        return False


# ---------- 模型操作（纯逻辑，可单测） ----------
def pick_template(models):
    for m in models:
        if m.get("externalModelName") == "gemini-4-hydrogen":
            return m
    for m in models:
        if "nasmy" in (m.get("apiUrl") or ""):
            return m
    return models[0] if models else None


def internal_name(model_id):
    return "models/" + re.sub(r"[^A-Za-z0-9._-]", "-", model_id)


def normalize_url(url):
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def validate_url(url):
    if not re.match(r"^https?://[^/\s@]+", url or ""):
        raise ValueError("API 链接格式不对，须为 http/https 开头且不含账号密码")
    return normalize_url(url)


def parse_int(text, label):
    text = (text or "").strip()
    if not text:
        return None
    value = int(text.replace(",", "").replace("_", ""))
    if value <= 0:
        raise ValueError(f"{label} 必须是正整数")
    return value


# 上游 antigravity-add-model 支持的四种 apiFormat
API_FORMATS = {
    "OpenAI 兼容 (openai)": "openai",
    "OpenAI Responses (responses)": "responses",
    "Anthropic / Claude (anthropic)": "anthropic",
    "Google Gemini (google)": "google",
}

# 常用服务商预设：名称 -> (provider, apiFormat, 默认链接)
PRESETS = {
    "自定义": ("custom", "openai", ""),
    "OpenAI": ("openai", "openai", "https://api.openai.com/v1"),
    "Anthropic": ("anthropic", "anthropic", "https://api.anthropic.com/v1"),
    "Google Gemini": ("google", "google", "https://generativelanguage.googleapis.com/v1beta"),
    "OpenRouter": ("openrouter", "openai", "https://openrouter.ai/api/v1"),
    "DeepSeek": ("deepseek", "openai", "https://api.deepseek.com/v1"),
    "Ollama 本地": ("ollama", "openai", "http://127.0.0.1:11434/v1"),
    "LM Studio 本地": ("lmstudio", "openai", "http://127.0.0.1:1234/v1"),
}


def _headers(api_format, api_key):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if api_format == "anthropic":
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif api_format == "google":
        if api_key:
            headers["x-goog-api-key"] = api_key
    elif api_key:
        headers["Authorization"] = "Bearer " + api_key
    return headers


def _request_json(method, url, api_format, api_key, body=None, timeout=30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=_headers(api_format, api_key))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200].strip()
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code}" + (f"：{detail}" if detail else "")) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"连不上 {url}（{e.reason}）") from e


def fetch_model_ids(api_url, api_key="", timeout=20, api_format="openai"):
    """按协议拉取模型 ID 列表。"""
    base = validate_url(api_url)
    payload = _request_json("GET", base + "/models", api_format, api_key, timeout=timeout)
    ids = []
    if api_format == "google":
        for item in payload.get("models") or []:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            mid = (item.get("name") or "").removeprefix("models/")
            if mid and mid not in ids:
                ids.append(mid)
    else:
        for item in payload.get("data") or payload.get("models") or []:
            mid = (item.get("id") or item.get("name")) if isinstance(item, dict) else str(item)
            if mid and mid not in ids:
                ids.append(mid)
    if not ids:
        raise RuntimeError("接口返回了，但没解析到模型列表（检查协议选得对不对）")
    return ids


def test_model(api_url, api_key, api_format, model_id, timeout=60):
    """给模型发一条极短消息，返回 (耗时毫秒, 回复片段)。"""
    base = validate_url(api_url)
    start = time.time()
    if api_format == "anthropic":
        payload = _request_json("POST", base + "/messages", api_format, api_key, {
            "model": model_id, "max_tokens": 16,
            "messages": [{"role": "user", "content": "ping"}]}, timeout)
        reply = "".join(b.get("text", "") for b in payload.get("content") or []
                        if isinstance(b, dict))
    elif api_format == "google":
        payload = _request_json(
            "POST", f"{base}/models/{model_id}:generateContent", api_format, api_key,
            {"contents": [{"parts": [{"text": "ping"}]}],
             "generationConfig": {"maxOutputTokens": 16}}, timeout)
        parts = ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        reply = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    elif api_format == "responses":
        payload = _request_json("POST", base + "/responses", api_format, api_key, {
            "model": model_id, "input": "ping", "max_output_tokens": 16}, timeout)
        reply = payload.get("output_text") or ""
        if not reply:
            for item in payload.get("output") or []:
                for part in (item.get("content") or []) if isinstance(item, dict) else []:
                    if isinstance(part, dict):
                        reply += part.get("text", "")
    else:
        payload = _request_json("POST", base + "/chat/completions", api_format, api_key, {
            "model": model_id, "max_tokens": 16,
            "messages": [{"role": "user", "content": "ping"}]}, timeout)
        choices = payload.get("choices") or [{}]
        reply = (choices[0].get("message") or {}).get("content") or ""
    return int((time.time() - start) * 1000), (reply or "").strip()[:80]


def add_models(data, model_ids, api_url="", api_key="",
               context_window=None, max_output=None, display_prefix="",
               use_empty_key=False, api_format="", provider=""):
    """把 model_ids 加入 data，返回 (added, skipped)。

    同一个模型 ID 可以在不同连接上各加一份，内部名/显示名自动加后缀区分。
    use_empty_key=True 时新模型用空密钥（本地无鉴权服务），不复制模板密钥。
    """
    template = pick_template(data["models"])
    if template is None:
        raise ValueError("配置里没有任何模型可作模板，请先在 Antigravity 界面添加一个")
    effective_url = validate_url(api_url) if api_url else (template.get("apiUrl") or "")
    existing_pairs = {(m.get("externalModelName"), normalize_url(m.get("apiUrl") or ""))
                      for m in data["models"]}
    existing_names = {m.get("name") for m in data["models"]}
    existing_displays = {m.get("displayName") for m in data["models"]}
    added, skipped = [], []
    for model_id in model_ids:
        model_id = model_id.strip()
        if not model_id:
            continue
        if (model_id, normalize_url(effective_url)) in existing_pairs:
            skipped.append(model_id)
            continue
        name = internal_name(model_id)
        display = (display_prefix + model_id) if display_prefix else model_id
        suffix = 2
        base_name, base_display = name, display
        while name in existing_names or display in existing_displays:
            name = f"{base_name}-{suffix}"
            display = f"{base_display}-{suffix}"
            suffix += 1
        new = json.loads(json.dumps(template))  # 深拷贝模板
        new["name"] = name
        new["displayName"] = display
        new["externalModelName"] = model_id
        if api_url:
            new["apiUrl"] = effective_url
        if api_format:
            new["apiFormat"] = api_format
        if provider:
            new["provider"] = provider
        if api_url or (api_format and api_format != template.get("apiFormat")):
            # 换连接/协议时不复制模板的自定义请求头和分组/兜底设置，避免冲突或泄漏。
            for field in ("customHeaders", "effortGroup", "fallbackModels",
                          "googleAccounts", "googleProject", "googlePool"):
                new.pop(field, None)
        if use_empty_key:
            new["apiKey"] = ""
            new["encrypted"] = False
        elif api_key:
            new["apiKey"] = api_key
            new["encrypted"] = False  # Antigravity 下次启动自动加密
        if context_window is not None:
            new["contextWindow"] = context_window
        if max_output is not None:
            new["maxOutputTokens"] = max_output
        data["models"].append(new)
        existing_pairs.add((model_id, normalize_url(effective_url)))
        existing_names.add(name)
        existing_displays.add(display)
        added.append(model_id)
    return added, skipped


def update_models(data, external_ids, api_url="", api_key="",
                  context_window=None, max_output=None):
    """更新指定模型的链接/密钥/上下文，返回更新数量。"""
    count = 0
    for m in data["models"]:
        if m.get("externalModelName") not in external_ids:
            continue
        if api_url:
            m["apiUrl"] = validate_url(api_url)
        if api_key:
            m["apiKey"] = api_key
            m["encrypted"] = False
        if context_window is not None:
            m["contextWindow"] = context_window
        if max_output is not None:
            m["maxOutputTokens"] = max_output
        count += 1
    return count


def remove_models(data, external_ids):
    if len(external_ids) >= len(data["models"]):
        raise ValueError("不能移除全部模型")
    before = len(data["models"])
    data["models"] = [m for m in data["models"]
                      if m.get("externalModelName") not in external_ids]
    return before - len(data["models"])


# ---------- GUI ----------
def main():
    import copy
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title(f"Antigravity 模型管理 v{APP_VERSION}")
    root.geometry("900x700")
    root.minsize(780, 600)

    # data = 磁盘上的配置；work = 内存中的待保存副本，所有修改先改 work，
    # 点「保存」才一次性写入 JSON。
    state = {"data": {"models": []}, "work": {"models": []},
             "fetched": [], "checks": {}, "dirty": False,
             "provider": "custom", "format_dirty": False}

    def set_dirty(flag=True):
        state["dirty"] = flag
        save_btn.config(state="normal" if flag else "disabled",
                        text="保存到配置文件 ●" if flag else "保存到配置文件")
        if flag:
            status.set("有未保存的修改，确认无误后点「保存到配置文件」才会写入 JSON。")

    def reload():
        try:
            state["data"] = load_config()
        except Exception as e:
            messagebox.showerror("读取配置失败", f"{CONFIG_PATH}\n{e}")
            state["data"] = {"models": []}
        state["work"] = copy.deepcopy(state["data"])
        template = pick_template(state["work"]["models"])
        if template and not url_var.get():
            url_var.set(template.get("apiUrl", ""))
            fmt = template.get("apiFormat") or "openai"
            for label, value in API_FORMATS.items():
                if value == fmt:
                    format_var.set(label)
            state["provider"] = template.get("provider") or "custom"
            state["format_dirty"] = False
        refresh_table()
        refresh_checks()
        set_dirty(False)
        status.set(f"配置文件：{CONFIG_PATH}    现有模型 {len(state['work']['models'])} 个")

    def refresh_table():
        for row in tree.get_children():
            tree.delete(row)
        for m in state["work"]["models"]:
            tree.insert("", "end", iid=m.get("name"), values=(
                m.get("displayName", ""), m.get("externalModelName", ""),
                m.get("apiFormat", "openai"), m.get("apiUrl", ""),
                m.get("contextWindow", ""), m.get("maxOutputTokens", "")))

    def existing_ids_for_url():
        url = normalize_url(url_var.get().strip())
        return {m.get("externalModelName") for m in state["work"]["models"]
                if normalize_url(m.get("apiUrl") or "") == url}

    def refresh_checks():
        """按当前链接下已添加的模型，刷新复选框勾选状态。"""
        existing = existing_ids_for_url()
        for mid, var in state["checks"].items():
            var.set(mid in existing)

    # 顶部：连接设置
    conn = ttk.LabelFrame(root, text="API 连接（拉取模型 / 添加新模型 / 更换已有模型共用）")
    conn.pack(fill="x", padx=10, pady=(10, 6))
    url_var, key_var = tk.StringVar(), tk.StringVar()
    ttk.Label(conn, text="API 链接").grid(row=0, column=0, padx=6, pady=6, sticky="e")
    url_entry = ttk.Entry(conn, textvariable=url_var, width=52)
    url_entry.grid(row=0, column=1, pady=6, sticky="we")
    ttk.Label(conn, text="API 密钥").grid(row=0, column=2, padx=6, pady=6, sticky="e")
    ttk.Entry(conn, textvariable=key_var, width=34, show="*").grid(row=0, column=3, pady=6, sticky="we")
    conn.columnconfigure(1, weight=1)
    ttk.Label(conn, text="密钥不回显；配置里的旧密钥是加密的，拉取/测试时需手动填。改链接后复选框按该链接下已添加的模型显示。",
              foreground="#666").grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 6))
    url_entry.bind("<FocusOut>", lambda _e: refresh_checks())

    preset_var = tk.StringVar(value="自定义")
    format_var = tk.StringVar(value="OpenAI 兼容 (openai)")
    ttk.Label(conn, text="服务商预设").grid(row=1, column=0, padx=6, pady=(0, 6), sticky="e")
    preset_box = ttk.Combobox(conn, textvariable=preset_var, values=list(PRESETS),
                              state="readonly", width=24)
    preset_box.grid(row=1, column=1, pady=(0, 6), sticky="w")
    ttk.Label(conn, text="协议").grid(row=1, column=2, padx=6, pady=(0, 6), sticky="e")
    format_box = ttk.Combobox(conn, textvariable=format_var, values=list(API_FORMATS),
                              state="readonly", width=32)
    format_box.grid(row=1, column=3, pady=(0, 6), sticky="w")

    def current_format():
        return API_FORMATS.get(format_var.get(), "openai")

    def on_preset(_e=None):
        provider, fmt, url = PRESETS[preset_var.get()]
        state["provider"] = provider
        state["format_dirty"] = True
        for label, value in API_FORMATS.items():
            if value == fmt:
                format_var.set(label)
        if url:
            url_var.set(url)
        refresh_checks()

    preset_box.bind("<<ComboboxSelected>>", on_preset)
    format_box.bind("<<ComboboxSelected>>",
                    lambda _e: state.__setitem__("format_dirty", True))

    # 中部：拉取 + 复选框列表
    add_box = ttk.LabelFrame(root, text="拉取模型（勾选 = 已添加/将添加，取消勾选 = 将移除，点保存才生效）")
    add_box.pack(fill="x", padx=10, pady=6)

    search_var = tk.StringVar()
    search_row = ttk.Frame(add_box)
    search_row.grid(row=0, column=0, columnspan=2, padx=6, pady=(6, 0), sticky="we")
    ttk.Label(search_row, text="搜索过滤").pack(side="left")
    ttk.Entry(search_row, textvariable=search_var).pack(side="left", fill="x", expand=True, padx=6)
    search_count = ttk.Label(search_row, text="", foreground="#666")
    search_count.pack(side="left")

    canvas = tk.Canvas(add_box, height=150, highlightthickness=1, highlightbackground="#ccc")
    scrollbar = ttk.Scrollbar(add_box, orient="vertical", command=canvas.yview)
    check_frame = ttk.Frame(canvas)
    check_frame.bind("<Configure>",
                     lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=check_frame, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.grid(row=1, column=0, rowspan=3, padx=(6, 0), pady=6, sticky="nsew")
    scrollbar.grid(row=1, column=1, rowspan=3, pady=6, sticky="ns")
    add_box.columnconfigure(0, weight=1)
    canvas.bind_all("<MouseWheel>",
                    lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

    ctx_var, out_var, prefix_var = (tk.StringVar(value="1048576"),
                                    tk.StringVar(value="65536"), tk.StringVar())
    ttk.Label(add_box, text="上下文大小").grid(row=1, column=2, padx=6, sticky="e")
    ttk.Entry(add_box, textvariable=ctx_var, width=14).grid(row=1, column=3, sticky="w")
    ttk.Label(add_box, text="最大输出").grid(row=2, column=2, padx=6, sticky="e")
    ttk.Entry(add_box, textvariable=out_var, width=14).grid(row=2, column=3, sticky="w")
    ttk.Label(add_box, text="显示名前缀").grid(row=3, column=2, padx=6, sticky="e")
    ttk.Entry(add_box, textvariable=prefix_var, width=14).grid(row=3, column=3, sticky="w")
    ttk.Label(add_box, text="新模型用上面的上下文/输出，留空 = 沿用模板", foreground="#666").grid(
        row=0, column=2, columnspan=2, sticky="w", padx=6, pady=(6, 0))

    def render_checks():
        """按搜索框内容过滤显示复选框；勾选状态保存在 state["checks"]，过滤不丢失。"""
        for child in check_frame.winfo_children():
            child.destroy()
        keyword = search_var.get().strip().lower()
        shown = 0
        for mid in state["fetched"]:
            if keyword and keyword not in mid.lower():
                continue
            ttk.Checkbutton(check_frame, text=mid, variable=state["checks"][mid],
                            command=lambda: set_dirty(True)).pack(anchor="w", padx=4)
            shown += 1
        if state["fetched"]:
            search_count.config(text=f"{shown}/{len(state['fetched'])}")
        canvas.yview_moveto(0)

    def build_checks(ids):
        existing = existing_ids_for_url()
        state["checks"] = {mid: tk.BooleanVar(value=mid in existing) for mid in ids}
        render_checks()

    search_var.trace_add("write", lambda *_a: render_checks())

    def do_fetch():
        url, key = url_var.get().strip(), key_var.get().strip()
        if not url:
            messagebox.showwarning("缺链接", "先填 API 链接")
            return
        fetch_btn.config(state="disabled", text="拉取中…")

        def work():
            try:
                ids, err = fetch_model_ids(url, key, api_format=current_format()), None
            except Exception as e:
                ids, err = [], str(e)

            def done():
                fetch_btn.config(state="normal", text="拉取模型列表")
                if err:
                    messagebox.showerror("拉取失败", err)
                    return
                state["fetched"] = ids
                build_checks(ids)
                status.set(f"拉取到 {len(ids)} 个模型，已添加的默认勾选；"
                           "改完勾选后点「应用勾选到待保存列表」，最后点保存。")
            root.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def apply_checks():
        """把复选框状态应用到待保存副本（不写文件）。"""
        if not state["fetched"]:
            messagebox.showwarning("还没拉取", "先点「拉取模型列表」")
            return
        url = normalize_url(url_var.get().strip())
        existing = existing_ids_for_url()
        checked = {mid for mid, var in state["checks"].items() if var.get()}
        to_add = [mid for mid in state["fetched"] if mid in checked and mid not in existing]
        to_remove = [mid for mid in state["fetched"] if mid not in checked and mid in existing]

        manual = manual_var.get().strip()
        if manual:
            to_add += [s.strip() for s in re.split(r"[,;\s]+", manual) if s.strip()]
            manual_var.set("")

        if not to_add and not to_remove:
            messagebox.showinfo("没有变化", "勾选状态和当前列表一致，没有要应用的修改。")
            return
        if to_remove and not messagebox.askyesno(
                "确认移除",
                "取消勾选的模型将从待保存列表移除（点保存后才写文件）：\n"
                + "\n".join(to_remove)):
            return

        use_empty_key = False
        template = pick_template(state["work"]["models"])
        if (to_add and url and template
                and url != normalize_url(template.get("apiUrl") or "")
                and not key_var.get().strip()):
            choice = messagebox.askyesnocancel(
                "新链接没填密钥",
                "你填了新链接但没填密钥。直接沿用模板密钥的话，它之后会被发送到新链接。\n\n"
                "是 = 确认沿用模板密钥\n否 = 使用空密钥（本地无鉴权服务）\n取消 = 不应用")
            if choice is None:
                return
            use_empty_key = not choice

        try:
            ctx = parse_int(ctx_var.get(), "上下文大小")
            out = parse_int(out_var.get(), "最大输出")
            removed = 0
            if to_remove:
                # 只移除当前链接下的同名模型，其他连接的不动。
                keep = [m for m in state["work"]["models"]
                        if not (m.get("externalModelName") in to_remove
                                and normalize_url(m.get("apiUrl") or "") == url)]
                if not keep:
                    raise ValueError("不能移除全部模型")
                removed = len(state["work"]["models"]) - len(keep)
                state["work"]["models"] = keep
            added, skipped = add_models(
                state["work"], to_add,
                api_url=url_var.get().strip(), api_key=key_var.get().strip(),
                context_window=ctx, max_output=out,
                display_prefix=prefix_var.get().strip(),
                use_empty_key=use_empty_key,
                api_format=current_format(), provider=state["provider"]) if to_add else ([], [])
        except Exception as e:
            messagebox.showerror("应用失败", str(e))
            state["work"] = copy.deepcopy(state["data"]) if not state["dirty"] else state["work"]
            refresh_table()
            return
        refresh_table()
        refresh_checks()
        set_dirty(True)
        msg = []
        if added:
            msg.append("待添加：" + ", ".join(added))
        if removed:
            msg.append(f"待移除 {removed} 个")
        if skipped:
            msg.append("已存在跳过：" + ", ".join(skipped))
        status.set("；".join(msg) + "。确认无误后点「保存到配置文件」。")

    def do_test_connection():
        url, key = url_var.get().strip(), key_var.get().strip()
        if not url:
            messagebox.showwarning("缺链接", "先填 API 链接")
            return
        status.set("测试连接中…")

        def work():
            try:
                start = time.time()
                ids = fetch_model_ids(url, key, api_format=current_format())
                msg = (f"连接正常：{current_format()} 协议拉到 {len(ids)} 个模型，"
                       f"耗时 {int((time.time() - start) * 1000)} ms")
            except Exception as e:
                msg = f"连接失败：{e}"
            root.after(0, lambda: (status.set(msg),
                                   messagebox.showinfo("测试连接", msg)))
        threading.Thread(target=work, daemon=True).start()

    def do_test_model():
        url, key = url_var.get().strip(), key_var.get().strip()
        if not url:
            messagebox.showwarning("缺链接", "先填 API 链接")
            return
        model_id = ""
        names = selected_names()
        if names:
            for m in state["work"]["models"]:
                if m.get("name") == names[0]:
                    model_id = m.get("externalModelName", "")
                    break
        if not model_id:
            checked = [mid for mid in state["fetched"] if state["checks"][mid].get()]
            model_id = checked[0] if checked else manual_var.get().strip().split(",")[0].strip()
        if not model_id:
            messagebox.showwarning("没选模型",
                                   "先在下方列表选中一个模型，或勾选/手动输入一个模型 ID")
            return
        if not key and not messagebox.askyesno(
                "没填密钥", "没填密钥（配置里的旧密钥读不出来）。本地无鉴权服务可继续，确定测试吗？"):
            return
        status.set(f"测试模型 {model_id} 生成中…")

        def work():
            try:
                ms, reply = test_model(url, key, current_format(), model_id)
                msg = f"模型 {model_id} 正常：耗时 {ms} ms，回复：{reply or '(空)'}"
            except Exception as e:
                msg = f"模型 {model_id} 测试失败：{e}"
            root.after(0, lambda: (status.set(msg),
                                   messagebox.showinfo("测试模型", msg)))
        threading.Thread(target=work, daemon=True).start()

    btns = ttk.Frame(add_box)
    btns.grid(row=4, column=0, columnspan=4, padx=6, pady=(0, 6), sticky="w")
    fetch_btn = ttk.Button(btns, text="拉取模型列表", command=do_fetch)
    fetch_btn.pack(side="left")
    ttk.Button(btns, text="应用勾选到待保存列表", command=apply_checks).pack(side="left", padx=6)
    ttk.Button(btns, text="测试连接", command=do_test_connection).pack(side="left")
    ttk.Button(btns, text="测试选中模型", command=do_test_model).pack(side="left", padx=6)
    manual_var = tk.StringVar()
    ttk.Label(btns, text="或手动输入模型 ID（逗号分隔）").pack(side="left", padx=(10, 4))
    ttk.Entry(btns, textvariable=manual_var, width=30).pack(side="left")

    # 下部：已有模型（待保存列表）
    exist_box = ttk.LabelFrame(root, text="模型列表（待保存，点保存才写入 JSON）")
    exist_box.pack(fill="both", expand=True, padx=10, pady=6)
    cols = ("display", "id", "fmt", "url", "ctx", "out")
    tree = ttk.Treeview(exist_box, columns=cols, show="headings", selectmode="extended", height=8)
    for col, title, width in [("display", "显示名", 170), ("id", "模型 ID", 170),
                              ("fmt", "协议", 80), ("url", "API 链接", 240),
                              ("ctx", "上下文", 90), ("out", "最大输出", 90)]:
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="w")
    tree.pack(fill="both", expand=True, padx=6, pady=6)

    def selected_names():
        return list(tree.selection())

    def do_update(scope_all=False):
        names = [m.get("name") for m in state["work"]["models"]] if scope_all \
            else selected_names()
        if not names:
            messagebox.showwarning("没选模型", "先在列表里选中要修改的模型")
            return
        try:
            ctx = parse_int(ctx_var.get(), "上下文大小")
            out = parse_int(out_var.get(), "最大输出")
            if (not url_var.get().strip() and not key_var.get().strip()
                    and ctx is None and out is None and not state["format_dirty"]):
                messagebox.showwarning("没改动", "链接、密钥、上下文、最大输出都是空的")
                return
            ids = {m.get("externalModelName") for m in state["work"]["models"]
                   if m.get("name") in names}
            # 按内部名精确更新，避免同 ID 不同连接互相影响。
            count = 0
            for m in state["work"]["models"]:
                if m.get("name") not in names:
                    continue
                if url_var.get().strip():
                    m["apiUrl"] = validate_url(url_var.get().strip())
                if key_var.get().strip():
                    m["apiKey"] = key_var.get().strip()
                    m["encrypted"] = False
                if ctx is not None:
                    m["contextWindow"] = ctx
                if out is not None:
                    m["maxOutputTokens"] = out
                if state["format_dirty"]:
                    m["apiFormat"] = current_format()
                    m["provider"] = state["provider"]
                count += 1
        except Exception as e:
            messagebox.showerror("修改失败", str(e))
            return
        refresh_table()
        refresh_checks()
        set_dirty(True)
        status.set(f"已把设置应用到 {count} 个待保存模型，点保存后写入 JSON。")

    def do_remove():
        names = selected_names()
        if not names:
            messagebox.showwarning("没选模型", "先在列表里选中要移除的模型")
            return
        if len(names) >= len(state["work"]["models"]):
            messagebox.showwarning("不能全删", "不能移除全部模型")
            return
        if not messagebox.askyesno("确认移除", f"将从待保存列表移除 {len(names)} 个模型（点保存后才写文件）。"):
            return
        state["work"]["models"] = [m for m in state["work"]["models"]
                                   if m.get("name") not in names]
        refresh_table()
        refresh_checks()
        set_dirty(True)

    ops = ttk.Frame(exist_box)
    ops.pack(fill="x", padx=6, pady=(0, 6))
    ttk.Button(ops, text="把上面设置应用到选中模型", command=lambda: do_update(False)).pack(side="left")
    ttk.Button(ops, text="应用到全部模型", command=lambda: do_update(True)).pack(side="left", padx=6)
    ttk.Button(ops, text="移除选中模型", command=do_remove).pack(side="left")
    ttk.Button(ops, text="放弃修改并刷新", command=reload).pack(side="right")

    # 底部：统一保存
    bottom = ttk.Frame(root)
    bottom.pack(fill="x", padx=10, pady=(0, 10))
    status = tk.StringVar()
    ttk.Label(bottom, textvariable=status, foreground="#444").pack(side="left", fill="x", expand=True)

    def do_save():
        if antigravity_running():
            messagebox.showwarning(
                "Antigravity 还在运行",
                "请完全退出 Antigravity（包括托盘图标）后再保存，\n"
                "否则它退出时可能把旧配置写回去覆盖你的修改。")
            return
        try:
            backup = save_config(state["work"])
        except Exception as e:
            messagebox.showerror("保存失败", str(e))
            return
        state["data"] = copy.deepcopy(state["work"])
        refresh_checks()
        set_dirty(False)
        status.set(f"已保存到 {CONFIG_PATH}（备份 {backup.name}）")
        messagebox.showinfo("保存完成",
                            f"已写入配置文件，备份：{backup.name}\n"
                            "打开 Antigravity 检查模型列表；新填的密钥会自动加密。")

    save_btn = ttk.Button(bottom, text="保存到配置文件", command=do_save, state="disabled")
    save_btn.pack(side="right")

    def on_close():
        if state["dirty"] and not messagebox.askyesno(
                "有未保存的修改", "还有修改没保存，确定直接关闭吗？"):
            return
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)

    reload()
    if antigravity_running():
        status.set("提醒：Antigravity 还在运行，保存前请完全退出（包括托盘）。")
    root.mainloop()


if __name__ == "__main__":
    main()
