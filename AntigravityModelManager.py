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

APP_VERSION = "1.2.1"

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


def validate_model_edit(models, target_name, display, model_id, url):
    """编辑单个模型前的查重：显示名、(模型 ID, 链接) 都不能与其它模型撞。"""
    for m in models:
        if m.get("name") == target_name:
            continue
        if m.get("displayName") == display:
            raise ValueError(f"显示名「{display}」已被其它模型占用")
        if (m.get("externalModelName") == model_id
                and normalize_url(m.get("apiUrl") or "") == normalize_url(url)):
            raise ValueError(f"模型 {model_id} 在这个链接上已经存在")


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
    root.geometry("980x760")
    root.minsize(860, 640)

    # data = 磁盘配置；work = 待保存副本。所有修改先改 work，点保存才写 JSON。
    state = {"data": {"models": []}, "work": {"models": []},
             "fetched": [], "checks": {}, "dirty": False, "provider": "custom"}

    def change_summary():
        old = {m.get("name"): m for m in state["data"]["models"]}
        new = {m.get("name"): m for m in state["work"]["models"]}
        added = [new[k].get("displayName", k) for k in new if k not in old]
        removed = [old[k].get("displayName", k) for k in old if k not in new]
        modified = [new[k].get("displayName", k) for k in new
                    if k in old and new[k] != old[k]]
        parts = []
        if added:
            parts.append(f"新增 {len(added)}（{', '.join(added[:3])}）")
        if removed:
            parts.append(f"移除 {len(removed)}（{', '.join(removed[:3])}）")
        if modified:
            parts.append(f"修改 {len(modified)}（{', '.join(modified[:3])}）")
        return "；".join(parts)

    def set_dirty():
        summary = change_summary()
        state["dirty"] = bool(summary)
        save_btn.config(state="normal" if summary else "disabled",
                        text="保存到配置文件 ●" if summary else "保存到配置文件")
        pending.set(f"未保存修改：{summary}" if summary else "没有未保存的修改")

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
            set_format_box(format_var, template.get("apiFormat") or "openai")
            state["provider"] = template.get("provider") or "custom"
        refresh_table()
        refresh_checks()
        set_dirty()
        status.set(f"配置文件：{CONFIG_PATH}    现有模型 {len(state['work']['models'])} 个")

    def set_format_box(var, fmt):
        for label, value in API_FORMATS.items():
            if value == fmt:
                var.set(label)
                return
        var.set("OpenAI 兼容 (openai)")

    def refresh_table(keep_selection=True):
        selected = list(tree.selection()) if keep_selection else []
        for row in tree.get_children():
            tree.delete(row)
        for m in state["work"]["models"]:
            tree.insert("", "end", iid=m.get("name"), values=(
                "启用" if m.get("enabled", True) else "禁用",
                m.get("displayName", ""), m.get("externalModelName", ""),
                m.get("apiFormat", "openai"), m.get("apiUrl", ""),
                m.get("contextWindow", ""), m.get("maxOutputTokens", "")))
        alive = [s for s in selected if tree.exists(s)]
        if alive:
            tree.selection_set(alive)
        load_editor()

    def existing_ids_for_url():
        url = normalize_url(url_var.get().strip())
        return {m.get("externalModelName") for m in state["work"]["models"]
                if normalize_url(m.get("apiUrl") or "") == url}

    def refresh_checks():
        existing = existing_ids_for_url()
        for mid, var in state["checks"].items():
            var.set(mid in existing)

    # ===== 上块：添加模型 =====
    add_box = ttk.LabelFrame(root, text="添加模型（选服务商/协议，拉取后勾选添加）")
    add_box.pack(fill="x", padx=10, pady=(10, 6))

    preset_var = tk.StringVar(value="自定义")
    format_var = tk.StringVar(value="OpenAI 兼容 (openai)")
    url_var, key_var = tk.StringVar(), tk.StringVar()

    ttk.Label(add_box, text="服务商预设").grid(row=0, column=0, padx=6, pady=6, sticky="e")
    preset_box = ttk.Combobox(add_box, textvariable=preset_var, values=list(PRESETS),
                              state="readonly", width=20)
    preset_box.grid(row=0, column=1, pady=6, sticky="w")
    ttk.Label(add_box, text="协议").grid(row=0, column=2, padx=6, pady=6, sticky="e")
    ttk.Combobox(add_box, textvariable=format_var, values=list(API_FORMATS),
                 state="readonly", width=30).grid(row=0, column=3, pady=6, sticky="w")
    ttk.Label(add_box, text="API 链接").grid(row=1, column=0, padx=6, pady=(0, 6), sticky="e")
    url_entry = ttk.Entry(add_box, textvariable=url_var)
    url_entry.grid(row=1, column=1, columnspan=3, pady=(0, 6), sticky="we")
    ttk.Label(add_box, text="API 密钥").grid(row=1, column=4, padx=6, pady=(0, 6), sticky="e")
    ttk.Entry(add_box, textvariable=key_var, width=30, show="*").grid(
        row=1, column=5, pady=(0, 6), sticky="we")
    add_box.columnconfigure(1, weight=1)
    url_entry.bind("<FocusOut>", lambda _e: refresh_checks())

    def current_format():
        return API_FORMATS.get(format_var.get(), "openai")

    def on_preset(_e=None):
        provider, fmt, url = PRESETS[preset_var.get()]
        state["provider"] = provider
        set_format_box(format_var, fmt)
        if url:
            url_var.set(url)
        refresh_checks()
    preset_box.bind("<<ComboboxSelected>>", on_preset)

    search_var = tk.StringVar()
    search_row = ttk.Frame(add_box)
    search_row.grid(row=2, column=0, columnspan=4, padx=6, sticky="we")
    ttk.Label(search_row, text="搜索过滤").pack(side="left")
    ttk.Entry(search_row, textvariable=search_var).pack(side="left", fill="x", expand=True, padx=6)
    search_count = ttk.Label(search_row, text="", foreground="#666")
    search_count.pack(side="left")

    canvas = tk.Canvas(add_box, height=120, highlightthickness=1, highlightbackground="#ccc")
    scrollbar = ttk.Scrollbar(add_box, orient="vertical", command=canvas.yview)
    check_frame = ttk.Frame(canvas)
    check_frame.bind("<Configure>",
                     lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=check_frame, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.grid(row=3, column=0, columnspan=3, padx=(6, 0), pady=6, sticky="nsew")
    scrollbar.grid(row=3, column=3, pady=6, sticky="ns")
    canvas.bind_all("<MouseWheel>",
                    lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

    ctx_var, out_var, prefix_var = (tk.StringVar(value="1048576"),
                                    tk.StringVar(value="65536"), tk.StringVar())
    opts = ttk.Frame(add_box)
    opts.grid(row=2, column=4, columnspan=2, rowspan=2, padx=6, sticky="nw")
    ttk.Label(opts, text="新模型上下文").grid(row=0, column=0, sticky="e", pady=2)
    ttk.Entry(opts, textvariable=ctx_var, width=14).grid(row=0, column=1, pady=2)
    ttk.Label(opts, text="新模型最大输出").grid(row=1, column=0, sticky="e", pady=2)
    ttk.Entry(opts, textvariable=out_var, width=14).grid(row=1, column=1, pady=2)
    ttk.Label(opts, text="显示名前缀").grid(row=2, column=0, sticky="e", pady=2)
    ttk.Entry(opts, textvariable=prefix_var, width=14).grid(row=2, column=1, pady=2)
    ttk.Label(opts, text="留空 = 沿用模板", foreground="#666").grid(row=3, column=0, columnspan=2)

    def render_checks():
        for child in check_frame.winfo_children():
            child.destroy()
        keyword = search_var.get().strip().lower()
        shown = 0
        for mid in state["fetched"]:
            if keyword and keyword not in mid.lower():
                continue
            ttk.Checkbutton(check_frame, text=mid,
                            variable=state["checks"][mid]).pack(anchor="w", padx=4)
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
                           "勾好后点「添加勾选的模型」。")
            root.after(0, done)
        threading.Thread(target=work, daemon=True).start()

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

    def apply_add():
        """勾选的新增、取消勾选的移除，直接进待保存列表。"""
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
            messagebox.showinfo("没有变化", "先拉取并勾选要添加的模型，或手动输入模型 ID。")
            return
        if to_remove and not messagebox.askyesno(
                "确认移除", "取消勾选的模型将从待保存列表移除：\n" + "\n".join(to_remove)):
            return
        use_empty_key = False
        template = pick_template(state["work"]["models"])
        if (to_add and url and template
                and url != normalize_url(template.get("apiUrl") or "")
                and not key_var.get().strip()):
            choice = messagebox.askyesnocancel(
                "新链接没填密钥",
                "你填了新链接但没填密钥。直接沿用模板密钥的话，它之后会被发送到新链接。\n\n"
                "是 = 确认沿用模板密钥\n否 = 使用空密钥（本地无鉴权服务）\n取消 = 不添加")
            if choice is None:
                return
            use_empty_key = not choice
        snapshot = copy.deepcopy(state["work"])
        try:
            ctx = parse_int(ctx_var.get(), "上下文大小")
            out = parse_int(out_var.get(), "最大输出")
            removed = 0
            if to_remove:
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
            # 移除已先行、添加后失败时整体回滚，避免待保存列表半改半不改。
            state["work"] = snapshot
            refresh_table()
            refresh_checks()
            set_dirty()
            messagebox.showerror("添加失败", str(e))
            return
        refresh_table()
        refresh_checks()
        set_dirty()
        msg = []
        if added:
            msg.append("已加入待保存：" + ", ".join(added))
        if removed:
            msg.append(f"待移除 {removed} 个")
        if skipped:
            msg.append("已存在跳过：" + ", ".join(skipped))
        status.set("；".join(msg) + "。确认无误后点「保存到配置文件」。")

    btns = ttk.Frame(add_box)
    btns.grid(row=4, column=0, columnspan=6, padx=6, pady=(0, 6), sticky="w")
    fetch_btn = ttk.Button(btns, text="拉取模型列表", command=do_fetch)
    fetch_btn.pack(side="left")
    ttk.Button(btns, text="测试连接", command=do_test_connection).pack(side="left", padx=6)
    ttk.Button(btns, text="添加勾选的模型", command=apply_add).pack(side="left")
    manual_var = tk.StringVar()
    ttk.Label(btns, text="或手动输入模型 ID（逗号分隔）").pack(side="left", padx=(10, 4))
    ttk.Entry(btns, textvariable=manual_var, width=28).pack(side="left")

    # ===== 下块：已有模型 + 编辑面板 =====
    exist_box = ttk.LabelFrame(root, text="已有模型（点选后在右侧编辑，点保存才写入 JSON）")
    exist_box.pack(fill="both", expand=True, padx=10, pady=6)

    cols = ("enabled", "display", "id", "fmt", "url", "ctx", "out")
    tree = ttk.Treeview(exist_box, columns=cols, show="headings",
                        selectmode="extended", height=8)
    for col, title, width in [("enabled", "状态", 50), ("display", "显示名", 160),
                              ("id", "模型 ID", 160), ("fmt", "协议", 75),
                              ("url", "API 链接", 220), ("ctx", "上下文", 85),
                              ("out", "最大输出", 85)]:
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="w")
    tree.grid(row=0, column=0, padx=6, pady=6, sticky="nsew")
    exist_box.columnconfigure(0, weight=1)
    exist_box.rowconfigure(0, weight=1)

    editor = ttk.LabelFrame(exist_box, text="编辑选中模型")
    editor.grid(row=0, column=1, padx=(0, 6), pady=6, sticky="ns")
    ed_display, ed_id, ed_url, ed_key = (tk.StringVar(), tk.StringVar(),
                                         tk.StringVar(), tk.StringVar())
    ed_format = tk.StringVar(value="OpenAI 兼容 (openai)")
    ed_ctx, ed_out = tk.StringVar(), tk.StringVar()
    ed_enabled = tk.BooleanVar(value=True)
    ed_hint = tk.StringVar(value="在左侧点选一个模型")
    ttk.Label(editor, textvariable=ed_hint, foreground="#666").grid(
        row=0, column=0, columnspan=2, padx=6, pady=(6, 2), sticky="w")
    rows = [("显示名", ttk.Entry(editor, textvariable=ed_display, width=30)),
            ("模型 ID", ttk.Entry(editor, textvariable=ed_id, width=30)),
            ("协议", ttk.Combobox(editor, textvariable=ed_format,
                                  values=list(API_FORMATS), state="readonly", width=28)),
            ("API 链接", ttk.Entry(editor, textvariable=ed_url, width=30)),
            ("新密钥（空=不换）", ttk.Entry(editor, textvariable=ed_key, width=30, show="*")),
            ("上下文大小", ttk.Entry(editor, textvariable=ed_ctx, width=30)),
            ("最大输出", ttk.Entry(editor, textvariable=ed_out, width=30))]
    for i, (label, widget) in enumerate(rows, start=1):
        ttk.Label(editor, text=label).grid(row=i, column=0, padx=6, pady=2, sticky="e")
        widget.grid(row=i, column=1, padx=(0, 6), pady=2, sticky="w")
    ttk.Checkbutton(editor, text="启用这个模型", variable=ed_enabled).grid(
        row=8, column=1, sticky="w", pady=2)

    def selected_models():
        names = list(tree.selection())
        return [m for m in state["work"]["models"] if m.get("name") in names]

    def load_editor():
        models = selected_models()
        if len(models) == 1:
            m = models[0]
            ed_hint.set(f"正在编辑：{m.get('displayName', '')}")
            ed_display.set(m.get("displayName", ""))
            ed_id.set(m.get("externalModelName", ""))
            set_format_box(ed_format, m.get("apiFormat") or "openai")
            ed_url.set(m.get("apiUrl", ""))
            ed_key.set("")
            ed_ctx.set(m.get("contextWindow", ""))
            ed_out.set(m.get("maxOutputTokens", ""))
            ed_enabled.set(bool(m.get("enabled", True)))
        elif len(models) > 1:
            ed_hint.set(f"已选 {len(models)} 个：只能批量改上下文/最大输出")
        else:
            ed_hint.set("在左侧点选一个模型")

    tree.bind("<<TreeviewSelect>>", lambda _e: load_editor())

    def do_apply_edit():
        models = selected_models()
        if not models:
            messagebox.showwarning("没选模型", "先在左侧列表点选模型")
            return
        try:
            ctx = parse_int(ed_ctx.get(), "上下文大小")
            out = parse_int(ed_out.get(), "最大输出")
            if len(models) > 1:
                if ctx is None and out is None:
                    messagebox.showwarning("没改动", "批量模式只能改上下文/最大输出，请先填")
                    return
                for m in models:
                    if ctx is not None:
                        m["contextWindow"] = ctx
                    if out is not None:
                        m["maxOutputTokens"] = out
                status.set(f"已批量修改 {len(models)} 个模型的上下文/最大输出（待保存）。")
            else:
                m = models[0]
                new_display = ed_display.get().strip()
                new_id = ed_id.get().strip()
                if not new_display or not new_id:
                    raise ValueError("显示名和模型 ID 不能为空")
                new_url = (validate_url(ed_url.get().strip())
                           if ed_url.get().strip() else (m.get("apiUrl") or ""))
                validate_model_edit(state["work"]["models"], m.get("name"),
                                    new_display, new_id, new_url)
                use_empty_key = False
                if (normalize_url(new_url) != normalize_url(m.get("apiUrl") or "")
                        and not ed_key.get().strip()):
                    # 与添加区同一道防线：只改链接不填密钥时，旧密钥会被发到新主机。
                    choice = messagebox.askyesnocancel(
                        "改了链接没填密钥",
                        "你改了 API 链接但没填新密钥。直接保存的话，"
                        "这个模型原来的密钥之后会被发送到新链接。\n\n"
                        "是 = 确认沿用原密钥\n否 = 使用空密钥（本地无鉴权服务）\n"
                        "取消 = 不修改")
                    if choice is None:
                        return
                    use_empty_key = not choice
                m["displayName"] = new_display
                m["externalModelName"] = new_id
                m["apiFormat"] = API_FORMATS.get(ed_format.get(), "openai")
                m["apiUrl"] = new_url
                if use_empty_key:
                    m["apiKey"] = ""
                    m["encrypted"] = False
                elif ed_key.get().strip():
                    m["apiKey"] = ed_key.get().strip()
                    m["encrypted"] = False
                if ctx is not None:
                    m["contextWindow"] = ctx
                if out is not None:
                    m["maxOutputTokens"] = out
                m["enabled"] = bool(ed_enabled.get())
                status.set(f"已修改 {m['displayName']}（待保存，点保存后写入 JSON）。")
        except Exception as e:
            messagebox.showerror("修改失败", str(e))
            return
        refresh_table()
        refresh_checks()
        set_dirty()

    def do_test_model():
        models = selected_models()
        if len(models) != 1:
            messagebox.showwarning("没选模型", "在左侧列表选中一个模型再测试")
            return
        m = models[0]
        model_id = m.get("externalModelName", "")
        url, fmt = m.get("apiUrl", ""), m.get("apiFormat") or "openai"
        # 密钥优先用编辑面板填的新密钥，其次上方添加区的密钥。
        key = ed_key.get().strip() or key_var.get().strip()
        if not url:
            messagebox.showwarning("缺链接", "这个模型没有保存 API 链接")
            return
        if not key and not messagebox.askyesno(
                "没填密钥",
                "没填密钥（配置里的旧密钥读不出来）。\n"
                "在编辑面板「新密钥」或上方密钥框填一下；本地无鉴权服务可直接继续。确定测试吗？"):
            return
        status.set(f"测试模型 {model_id} 生成中…")

        def work():
            try:
                ms, reply = test_model(url, key, fmt, model_id)
                msg = f"模型 {model_id} 正常：耗时 {ms} ms，回复：{reply or '(空)'}"
            except Exception as e:
                msg = f"模型 {model_id} 测试失败：{e}"
            root.after(0, lambda: (status.set(msg),
                                   messagebox.showinfo("测试模型", msg)))
        threading.Thread(target=work, daemon=True).start()

    def do_remove():
        models = selected_models()
        if not models:
            messagebox.showwarning("没选模型", "先在左侧列表点选要移除的模型")
            return
        if len(models) >= len(state["work"]["models"]):
            messagebox.showwarning("不能全删", "不能移除全部模型")
            return
        names = [m.get("displayName", "") for m in models]
        if not messagebox.askyesno(
                "确认移除", "将从待保存列表移除：\n" + "\n".join(names)):
            return
        drop = {m.get("name") for m in models}
        state["work"]["models"] = [m for m in state["work"]["models"]
                                   if m.get("name") not in drop]
        refresh_table(keep_selection=False)
        refresh_checks()
        set_dirty()

    ed_btns = ttk.Frame(editor)
    ed_btns.grid(row=9, column=0, columnspan=2, padx=6, pady=6, sticky="w")
    ttk.Button(ed_btns, text="应用修改", command=do_apply_edit).pack(side="left")
    ttk.Button(ed_btns, text="测试这个模型", command=do_test_model).pack(side="left", padx=6)
    ttk.Button(ed_btns, text="移除", command=do_remove).pack(side="left")

    # ===== 底部：待保存栏 =====
    bottom = ttk.Frame(root)
    bottom.pack(fill="x", padx=10, pady=(0, 10))
    status = tk.StringVar()
    pending = tk.StringVar()
    ttk.Label(bottom, textvariable=status, foreground="#444").pack(
        side="top", fill="x", anchor="w")
    ttk.Label(bottom, textvariable=pending, foreground="#a60").pack(
        side="left", fill="x", expand=True)
    ttk.Button(bottom, text="放弃修改并刷新", command=reload).pack(side="right", padx=6)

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
        set_dirty()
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
