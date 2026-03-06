from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List
from flask import Flask, jsonify, request, Response
from openai import OpenAI

from brief import SECTION_ORDER, append_trailing_line_to_messages
from main import (
    apply_priority_assessment,
    run_generate_job,
    run_job,
    build_section_template_payloads,
    build_template_preview,
    build_template_payloads_for_bulletin,
    classify_items_for_relevance,
    cluster_items,
    dedupe_items,
    enrich_item,
    fetch_items,
    filter_recent,
    rank_items,
    read_sources,
    build_two_part_template_payloads,
    extract_template_bullets,
    load_latest_bulletin,
    load_sent_story_hashes,
    resolve_storage_dir,
    select_priority_items,
    split_by_sections,
    split_template_preview,
)
from dotenv import load_dotenv
from contacts_store import (
    available_categories as store_available_categories,
    list_contact_profiles as store_list_contact_profiles,
    add_contact as store_add_contact,
    remove_contact as store_remove_contact,
    set_contact_categories as store_set_contact_categories,
    set_contact_schedule as store_set_contact_schedule,
)

app = Flask(__name__)
load_dotenv()


def filter_bulletin_by_categories(bulletin: str, categories: List[str]) -> str:
    if not categories:
        return bulletin
    allowed = set(categories)
    section_headers = set(SECTION_ORDER)
    footer_prefixes = (
        "Overall Market Tone:",
        "Primary Watch:",
        "Generated at:",
        "整体市场基调：",
        "主要关注点：",
        "生成时间：",
    )
    lines = bulletin.splitlines()
    out: List[str] = []
    i = 0

    # Keep top header block before first section.
    while i < len(lines) and lines[i].strip() not in section_headers:
        out.append(lines[i])
        i += 1

    kept_any_section = False
    while i < len(lines):
        line = lines[i].strip()
        if line in section_headers:
            section_title = line
            section_block = [lines[i]]
            i += 1
            while i < len(lines):
                s = lines[i].strip()
                if s in section_headers or any(s.startswith(prefix) for prefix in footer_prefixes):
                    break
                section_block.append(lines[i])
                i += 1
            if section_title in allowed:
                kept_any_section = True
                out.extend(section_block)
                out.append("")
            continue
        if any(line.startswith(prefix) for prefix in footer_prefixes):
            out.append(lines[i])
        i += 1

    if categories and not kept_any_section:
        return ""
    return "\n".join(out).strip()


def build_recipient_send_preview(bulletin: str, categories: List[str]) -> Dict[str, Any]:
    filtered = filter_bulletin_by_categories(bulletin, categories)
    if not filtered:
        return {
            "status": "skipped",
            "reason": "No matching sections for selected categories.",
            "message_count": 0,
            "messages": [],
        }

    template_sid = os.getenv("WHATSAPP_TEMPLATE_SID", "").strip()
    if not template_sid:
        messages = append_trailing_line_to_messages(
            split_by_sections(filtered, max_len=1400),
            trailing_line="回复1续订",
            max_len=1400,
        )
        return {
            "status": "ready",
            "mode": "plain",
            "message_count": len(messages),
            "messages": messages,
        }

    use_full_bulletin_template = os.getenv(
        "WHATSAPP_TEMPLATE_USE_FULL_BULLETIN", "1"
    ).strip().lower() in {"1", "true", "yes", "on"}
    template_mode = os.getenv("WHATSAPP_TEMPLATE_MODE", "single").strip().lower()
    force_two_template_messages = os.getenv(
        "TEMPLATE_FORCE_TWO_PARTS", "1"
    ).strip().lower() in {"1", "true", "yes", "on"}

    payloads: List[Dict[str, str]] = build_template_payloads_for_bulletin(
        filtered,
        template_mode=template_mode,
        use_full_bulletin_template=use_full_bulletin_template,
        force_two_template_messages=force_two_template_messages,
        max_plain_equivalent_len=1400,
    )

    return {
        "status": "ready",
        "mode": "template",
        "template_mode": template_mode,
        "message_count": len(payloads),
        "messages": [p.get("1", "") for p in payloads],
    }


@app.get("/")
def healthcheck():
    return jsonify({"ok": True, "message": "Daily News Agent is running."})


@app.get("/contacts")
def contacts_page():
    html = """<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>联系人管理</title>
    <style>
      :root {
        --bg-1: #fff7f7;
        --bg-2: #f8efe7;
        --card: #ffffff;
        --text: #1e1f24;
        --muted: #6a6f7d;
        --brand: #c8102e;
        --brand-deep: #9d0d24;
        --gold: #a67c52;
        --danger: #b52134;
        --border: #e6d8ca;
      }
      body {
        margin: 0;
        font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", sans-serif;
        background:
          linear-gradient(160deg, rgba(200, 16, 46, 0.07), rgba(166, 124, 82, 0.05) 45%, rgba(255, 255, 255, 0.95)),
          radial-gradient(circle at 10% 0%, var(--bg-1) 0%, var(--bg-2) 70%);
        color: var(--text);
      }
      .wrap {
        max-width: 1280px;
        margin: 34px auto;
        padding: 0 24px;
      }
      .top {
        background: linear-gradient(90deg, var(--brand), var(--brand-deep));
        color: #fff;
        border-radius: 16px;
        padding: 18px 22px;
        margin-bottom: 14px;
        box-shadow: 0 14px 32px rgba(157, 13, 36, 0.28);
      }
      .top .bank {
        font-size: 13px;
        letter-spacing: 0.08em;
        opacity: 0.9;
        margin-bottom: 6px;
      }
      .top .title {
        font-size: 24px;
        font-weight: 700;
      }
      .card {
        background: var(--card);
        border: 1px solid var(--border);
        border-radius: 16px;
        padding: 24px;
        box-shadow: 0 12px 28px rgba(120, 70, 28, 0.1);
      }
      .intro {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        margin-bottom: 14px;
      }
      .count {
        padding: 6px 12px;
        border-radius: 999px;
        border: 1px solid rgba(166, 124, 82, 0.3);
        color: var(--gold);
        background: #fff9f3;
        font-size: 13px;
        font-weight: 600;
      }
      .guide {
        margin: 0 0 16px;
        border: 1px solid var(--border);
        border-radius: 12px;
        overflow: hidden;
        background: #fff;
      }
      .guide img {
        width: 100%;
        display: block;
      }
      .guide-note {
        margin: 0;
        padding: 10px 12px;
        font-size: 13px;
        color: var(--muted);
        border-top: 1px solid var(--border);
      }
      h1 {
        margin: 0;
        font-size: 28px;
      }
      p {
        margin: 0 0 18px;
        color: var(--muted);
      }
      .layout {
        display: grid;
        grid-template-columns: minmax(320px, 420px) minmax(0, 1fr);
        gap: 18px;
      }
      .panel {
        border: 1px solid var(--border);
        border-radius: 12px;
        padding: 16px;
        background: #fffdfb;
        box-shadow: 0 6px 16px rgba(120, 70, 28, 0.06);
      }
      .panel h2 {
        margin: 0 0 10px;
        font-size: 16px;
        color: var(--brand-deep);
      }
      .help-box {
        border: 1px solid #f0decb;
        background: #fff8f2;
        border-radius: 12px;
        padding: 12px 14px;
        margin: 0 0 16px;
      }
      .help-title {
        margin: 0 0 8px;
        font-size: 13px;
        font-weight: 700;
        color: #6b3d1f;
      }
      .help-steps {
        margin: 0;
        padding-left: 16px;
        color: #71563f;
        font-size: 12px;
      }
      .help-steps li {
        border: 0;
        margin: 0 0 4px;
        padding: 0;
        background: transparent;
        box-shadow: none;
      }
      .row {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
        margin-bottom: 10px;
      }
      .field {
        flex: 1 1 180px;
      }
      .field-label {
        font-size: 12px;
        color: var(--muted);
        margin: 0 0 6px;
      }
      input[type="text"],
      input[type="time"] {
        flex: 1 1 320px;
        min-width: 0;
        border: 1px solid var(--border);
        border-radius: 10px;
        padding: 12px;
        font-size: 14px;
        background: #fff;
        transition: border-color 0.2s ease, box-shadow 0.2s ease;
      }
      input[type="text"]:focus,
      input[type="time"]:focus {
        outline: none;
        border-color: rgba(200, 16, 46, 0.45);
        box-shadow: 0 0 0 3px rgba(200, 16, 46, 0.1);
      }
      input[type="checkbox"] {
        flex: 0 0 auto;
        width: 14px;
        height: 14px;
        margin: 0;
        accent-color: var(--brand);
      }
      button {
        border: 0;
        border-radius: 10px;
        padding: 12px 16px;
        font-size: 14px;
        font-weight: 600;
        cursor: pointer;
        transition: transform 0.12s ease, box-shadow 0.12s ease, filter 0.2s ease;
      }
      button:active {
        transform: translateY(1px);
      }
      .btn-add {
        background: linear-gradient(90deg, var(--brand), var(--brand-deep));
        color: #fff;
      }
      .btn-add:hover {
        filter: brightness(1.04);
      }
      .btn-del {
        background: #fff1f3;
        color: var(--danger);
        border: 1px solid rgba(181, 33, 52, 0.2);
      }
      .btn-ghost {
        background: #fff;
        color: #4f5968;
        border: 1px solid var(--border);
        padding: 8px 12px;
        font-size: 12px;
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        display: block;
        border: 1px solid var(--border);
        border-radius: 10px;
        padding: 14px;
        margin-bottom: 10px;
        background: #fff;
        transition: box-shadow 0.18s ease, border-color 0.18s ease;
      }
      li:hover {
        border-color: rgba(200, 16, 46, 0.2);
        box-shadow: 0 10px 18px rgba(120, 70, 28, 0.08);
      }
      .empty {
        color: var(--muted);
        padding: 8px 4px 0;
        font-size: 13px;
      }
      .status {
        margin-top: 10px;
        min-height: 0;
        font-size: 14px;
        font-weight: 600;
        border-radius: 10px;
        padding: 0;
        opacity: 0;
        transform: translateY(-4px);
        transition: opacity 0.2s ease, transform 0.2s ease, padding 0.2s ease;
      }
      .status.show {
        opacity: 1;
        transform: translateY(0);
        padding: 10px 12px;
      }
      .status.ok {
        color: #0f5132;
        background: #e9f9ef;
        border: 1px solid #b7ebc6;
      }
      .status.err {
        color: #842029;
        background: #fdecef;
        border: 1px solid #f3bcc4;
      }
      .tip {
        margin: 0;
        font-size: 12px;
        color: var(--muted);
      }
      .contact-card {
        display: grid;
        grid-template-columns: 1fr auto;
        gap: 12px 14px;
      }
      .number {
        font-weight: 600;
        color: #20242c;
      }
      .name {
        font-size: 12px;
        color: var(--muted);
        font-weight: 600;
        letter-spacing: 0.02em;
      }
      .contact-meta {
        grid-column: 1 / -1;
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }
      .meta-chip {
        display: inline-flex;
        align-items: center;
        padding: 3px 8px;
        border-radius: 999px;
        border: 1px solid var(--border);
        background: #fff8f3;
        color: #6a5848;
        font-size: 11px;
        font-weight: 600;
      }
      .meta-chip.ok {
        background: #edf8ef;
        border-color: #cde6d2;
        color: #2e6a3b;
      }
      .cat-box {
        grid-column: 1 / -1;
        border-top: 1px dashed var(--border);
        padding-top: 8px;
      }
      .cat-title {
        font-size: 12px;
        color: var(--muted);
        margin-bottom: 6px;
      }
      .cat-grid {
        display: flex;
        flex-wrap: wrap;
        gap: 6px 10px;
      }
      .cat-chip {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        padding: 4px 8px;
        border: 1px solid var(--border);
        border-radius: 999px;
        background: #fff;
        font-size: 12px;
      }
      .cat-actions {
        margin-top: 8px;
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }
      .btn-save {
        background: #fff5f6;
        color: var(--brand-deep);
        border: 1px solid rgba(200, 16, 46, 0.2);
        padding: 7px 12px;
        border-radius: 8px;
        font-size: 12px;
      }
      .sched-box {
        margin-top: 10px;
        border-top: 1px dashed var(--border);
        padding-top: 8px;
      }
      .sched-title {
        font-size: 12px;
        color: var(--muted);
        margin-bottom: 6px;
      }
      .sched-row {
        display: grid;
        grid-template-columns: auto 130px minmax(180px, 1fr) auto;
        gap: 8px;
        align-items: center;
      }
      .sched-row input[type="time"] {
        width: 130px;
      }
      .sched-row input[type="text"] {
        min-width: 180px;
      }
      .sched-toggle {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 12px;
        color: var(--muted);
      }
      .list-toolbar {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: 8px;
        margin-bottom: 8px;
      }
      .list-meta {
        margin: 0 0 10px;
        font-size: 12px;
        color: var(--muted);
      }
      .list-meta strong {
        color: #513421;
      }
      @media (min-width: 1081px) {
        .panel-form {
          position: sticky;
          top: 20px;
          align-self: start;
        }
      }
      @media (max-width: 1080px) {
        .layout {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 920px) {
        .sched-row {
          grid-template-columns: 1fr;
          align-items: stretch;
        }
      }
    </style>
  </head>
  <body>
    <div class="wrap">
      <div class="top">
        <div class="bank">CHINA MERCHANTS BANK · MELBOURNE</div>
        <div class="title">WhatsApp 联系人管理台</div>
      </div>
      <div class="card">
        <div class="guide">
          <div style="padding:10px 12px;font-size:13px;font-weight:700;color:#6b3d1f;border-bottom:1px solid var(--border);background:#fff8f2;">第一步：查看指引图片</div>
          <img src="/static/twilio-sandbox-guide.png" alt="Twilio WhatsApp Sandbox 指引图" />
        </div>
        <div class="intro">
          <h1>联系人管理 / Contact Manager</h1>
          <div class="count">当前联系人：<span id="contactCount">0</span></div>
        </div>
        <p>通过本页维护每日新闻推送名单，并可按联系人勾选关注分类。支持格式：<code>whatsapp:+614xxxxxxxx</code> 或 <code>+614xxxxxxxx</code>。</p>
        <p><strong>Notice:</strong> 未启用“自定义时间”时，默认按每日 <strong>09:00 AM</strong>（Australia/Melbourne）发送。</p>
        <div class="help-box">
          <p class="help-title">快速上手</p>
          <ol class="help-steps">
            <li>填写姓名和手机号，点击“添加联系人”。</li>
            <li>可选：勾选关注分类，不勾选则接收全部分类。</li>
            <li>可选：启用自定义时间，设置发送时间和时区。</li>
          </ol>
        </div>
        <div class="layout">
          <div class="panel panel-form">
            <h2>第二步：新增联系人</h2>
            <div class="row">
              <div class="field">
                <p class="field-label">姓名 Name *</p>
                <input id="nameInput" type="text" placeholder="例如 Alex" />
              </div>
              <div class="field">
                <p class="field-label">手机号 Phone *</p>
                <input id="contactInput" placeholder="例如 +61452296768" />
              </div>
              <button class="btn-add" onclick="addContact()">添加联系人</button>
            </div>
            <p class="tip">系统会自动标准化为 <code>whatsapp:+</code> 前缀并去重。</p>
            <div id="status" class="status"></div>
          </div>
          <div class="panel panel-list">
            <h2>联系人列表</h2>
            <div class="list-toolbar">
              <input id="searchInput" type="text" placeholder="搜索姓名或手机号" oninput="renderContacts(allContacts)" />
              <button class="btn-ghost" onclick="clearSearch()">清空</button>
            </div>
            <p id="listMeta" class="list-meta"></p>
            <ul id="contactList"></ul>
            <div id="empty" class="empty" style="display:none;">当前没有联系人。</div>
          </div>
        </div>
      </div>
    </div>
    <datalist id="tzOptions">
      <option value="Australia/Melbourne"></option>
      <option value="Australia/Sydney"></option>
      <option value="Asia/Shanghai"></option>
      <option value="Asia/Singapore"></option>
      <option value="Asia/Hong_Kong"></option>
      <option value="UTC"></option>
      <option value="America/New_York"></option>
      <option value="Europe/London"></option>
    </datalist>
    <script>
      let categoryOptions = [];
      let allContacts = [];

      async function loadContacts() {
        const res = await fetch('/api/contacts');
        const data = await res.json();
        categoryOptions = data.categories || [];
        allContacts = data.contacts || [];
        renderContacts(allContacts);
      }

      function renderContacts(contacts) {
        const list = document.getElementById('contactList');
        const empty = document.getElementById('empty');
        const count = document.getElementById('contactCount');
        const listMeta = document.getElementById('listMeta');
        const search = document.getElementById('searchInput');
        const q = (search ? search.value : '').trim().toLowerCase();
        const filtered = (contacts || []).filter((contact) => {
          const name = String(contact.name || '').toLowerCase();
          const number = String(contact.number || '').toLowerCase();
          return !q || name.includes(q) || number.includes(q);
        });
        list.innerHTML = '';
        count.textContent = String(filtered.length);
        if (listMeta) {
          listMeta.innerHTML = '显示 <strong>' + filtered.length + '</strong> / 共 <strong>' + (contacts || []).length + '</strong> 个联系人';
        }
        if (!filtered.length) {
          empty.textContent = q ? '没有匹配结果。' : '当前没有联系人。';
          empty.style.display = 'block';
          return;
        }
        empty.style.display = 'none';
        filtered.forEach((contact) => {
          const li = document.createElement('li');
          const card = document.createElement('div');
          card.className = 'contact-card';

          const span = document.createElement('span');
          span.className = 'number';
          span.textContent = contact.number;
          const name = document.createElement('span');
          name.className = 'name';
          name.textContent = contact.name || '未命名';
          const meta = document.createElement('div');
          meta.className = 'contact-meta';
          const schedChip = document.createElement('span');
          schedChip.className = 'meta-chip ' + (contact.schedule_enabled ? 'ok' : '');
          schedChip.textContent = contact.schedule_enabled
            ? ('自定义时间 ' + (contact.send_time || '09:00'))
            : '默认时间 09:00';
          const tzChip = document.createElement('span');
          tzChip.className = 'meta-chip';
          tzChip.textContent = contact.timezone || 'Australia/Melbourne';
          meta.appendChild(schedChip);
          meta.appendChild(tzChip);

          const btn = document.createElement('button');
          btn.className = 'btn-del';
          btn.textContent = '删除';
          btn.onclick = () => removeContact(contact.number);

          const catBox = document.createElement('div');
          catBox.className = 'cat-box';
          const catTitle = document.createElement('div');
          catTitle.className = 'cat-title';
          catTitle.textContent = '关注分类（勾选后仅发送这些分类；不勾选代表接收全部）';
          const catGrid = document.createElement('div');
          catGrid.className = 'cat-grid';
          const selected = new Set(contact.categories || []);
          const cbName = 'cats_' + contact.number.replace(/[^a-zA-Z0-9]/g, '_');
          categoryOptions.forEach((cat) => {
            const label = document.createElement('label');
            label.className = 'cat-chip';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.name = cbName;
            cb.value = cat;
            cb.checked = selected.has(cat);
            const text = document.createElement('span');
            text.textContent = cat;
            label.appendChild(cb);
            label.appendChild(text);
            catGrid.appendChild(label);
          });

          const actions = document.createElement('div');
          actions.className = 'cat-actions';
          const saveBtn = document.createElement('button');
          saveBtn.className = 'btn-save';
          saveBtn.textContent = '保存分类';
          saveBtn.onclick = () => saveCategories(contact.number, cbName);
          actions.appendChild(saveBtn);

          const schedBox = document.createElement('div');
          schedBox.className = 'sched-box';
          const schedTitle = document.createElement('div');
          schedTitle.className = 'sched-title';
          schedTitle.textContent = '发送时间设置（每个联系人可不同）';
          const schedRow = document.createElement('div');
          schedRow.className = 'sched-row';

          const schedToggle = document.createElement('label');
          schedToggle.className = 'sched-toggle';
          const enabledCb = document.createElement('input');
          enabledCb.type = 'checkbox';
          enabledCb.checked = Boolean(contact.schedule_enabled);
          const enabledText = document.createElement('span');
          enabledText.textContent = '启用自定义时间';
          schedToggle.appendChild(enabledCb);
          schedToggle.appendChild(enabledText);

          const timeInput = document.createElement('input');
          timeInput.type = 'time';
          timeInput.value = contact.send_time || '09:00';

          const tzInput = document.createElement('input');
          tzInput.type = 'text';
          tzInput.setAttribute('list', 'tzOptions');
          tzInput.placeholder = '时区，例如 Australia/Melbourne';
          tzInput.value = contact.timezone || 'Australia/Melbourne';

          const saveSchedBtn = document.createElement('button');
          saveSchedBtn.className = 'btn-save';
          saveSchedBtn.textContent = '保存时间';
          saveSchedBtn.onclick = () => saveSchedule(
            contact.number,
            enabledCb.checked,
            timeInput.value || '09:00',
            tzInput.value || 'Australia/Melbourne'
          );

          schedRow.appendChild(schedToggle);
          schedRow.appendChild(timeInput);
          schedRow.appendChild(tzInput);
          schedRow.appendChild(saveSchedBtn);
          schedBox.appendChild(schedTitle);
          schedBox.appendChild(schedRow);

          catBox.appendChild(catTitle);
          catBox.appendChild(catGrid);
          catBox.appendChild(actions);
          catBox.appendChild(schedBox);

          card.appendChild(name);
          card.appendChild(btn);
          card.appendChild(span);
          card.appendChild(meta);
          card.appendChild(catBox);
          li.appendChild(card);
          list.appendChild(li);
        });
      }

      function clearSearch() {
        const search = document.getElementById('searchInput');
        if (search) search.value = '';
        renderContacts(allContacts);
      }

      let statusTimer = null;
      function setStatus(msg, isError) {
        const status = document.getElementById('status');
        if (statusTimer) {
          clearTimeout(statusTimer);
          statusTimer = null;
        }
        if (!msg) {
          status.textContent = '';
          status.className = 'status';
          return;
        }
        status.textContent = (isError ? '❌ ' : '✅ ') + msg;
        status.className = 'status show ' + (isError ? 'err' : 'ok');
        if (!isError) {
          statusTimer = setTimeout(() => {
            status.className = 'status';
          }, 3200);
        }
      }

      async function addContact() {
        const nameInput = document.getElementById('nameInput');
        const input = document.getElementById('contactInput');
        const name = nameInput.value.trim();
        const contact = input.value.trim();
        if (!name) {
          setStatus('请输入姓名。', true);
          return;
        }
        if (!contact) {
          setStatus('请输入联系人号码。', true);
          return;
        }
        const res = await fetch('/api/contacts', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, contact })
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.message || '添加失败。', true);
          return;
        }
        nameInput.value = '';
        input.value = '';
        setStatus('添加成功。', false);
        allContacts = data.contacts || [];
        renderContacts(allContacts);
      }

      async function removeContact(contact) {
        if (!confirm('确认删除该联系人吗？')) {
          return;
        }
        const res = await fetch('/api/contacts', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ contact })
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.message || '删除失败。', true);
          return;
        }
        setStatus('删除成功。', false);
        allContacts = data.contacts || [];
        renderContacts(allContacts);
      }

      async function saveCategories(contact, cbName) {
        const checked = Array.from(document.querySelectorAll('input[name="' + cbName + '"]:checked'))
          .map((el) => el.value);
        const res = await fetch('/api/contacts/categories', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ contact, categories: checked })
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.message || '分类保存失败。', true);
          return;
        }
        setStatus('分类已保存。', false);
        allContacts = data.contacts || [];
        renderContacts(allContacts);
      }

      async function saveSchedule(contact, scheduleEnabled, sendTime, timezone) {
        const res = await fetch('/api/contacts/schedule', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            contact,
            schedule_enabled: scheduleEnabled,
            send_time: sendTime,
            timezone
          })
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.message || '时间保存失败。', true);
          return;
        }
        setStatus('发送时间已保存。', false);
        allContacts = data.contacts || [];
        renderContacts(allContacts);
      }

      loadContacts().catch(() => setStatus('加载联系人失败。', true));
    </script>
  </body>
</html>
"""
    return Response(html, mimetype="text/html")


@app.get("/api/contacts")
def list_contacts_api():
    try:
        contacts = store_list_contact_profiles()
        return jsonify({"ok": True, "contacts": contacts, "categories": store_available_categories()})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/api/contacts")
def add_contact():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    contact = str(data.get("contact", "")).strip()
    if not name:
        return jsonify({"ok": False, "message": "Missing name."}), 400
    if not contact:
        return jsonify({"ok": False, "message": "Missing contact."}), 400
    try:
        store_add_contact(contact, name=name)
        updated_profiles = store_list_contact_profiles()
        return jsonify({"ok": True, "contacts": updated_profiles, "categories": store_available_categories()})
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.delete("/api/contacts")
def delete_contact():
    data = request.get_json(silent=True) or {}
    contact = str(data.get("contact", "")).strip()
    if not contact:
        return jsonify({"ok": False, "message": "Missing contact."}), 400
    try:
        store_remove_contact(contact)
        updated_profiles = store_list_contact_profiles()
        return jsonify({"ok": True, "contacts": updated_profiles, "categories": store_available_categories()})
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.put("/api/contacts/categories")
def update_contact_categories():
    data = request.get_json(silent=True) or {}
    contact = str(data.get("contact", "")).strip()
    categories = data.get("categories", [])
    if not contact:
        return jsonify({"ok": False, "message": "Missing contact."}), 400
    if not isinstance(categories, list):
        return jsonify({"ok": False, "message": "Invalid categories."}), 400
    try:
        updated = store_set_contact_categories(contact, [str(c) for c in categories])
        return jsonify({"ok": True, "contacts": updated, "categories": store_available_categories()})
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.put("/api/contacts/schedule")
def update_contact_schedule():
    data = request.get_json(silent=True) or {}
    contact = str(data.get("contact", "")).strip()
    schedule_enabled = bool(data.get("schedule_enabled", False))
    send_time = str(data.get("send_time", "")).strip()
    timezone_name = str(data.get("timezone", "")).strip()
    if not contact:
        return jsonify({"ok": False, "message": "Missing contact."}), 400
    if not send_time:
        return jsonify({"ok": False, "message": "Missing send_time (HH:MM)."}), 400
    if not timezone_name:
        return jsonify({"ok": False, "message": "Missing timezone."}), 400
    try:
        updated = store_set_contact_schedule(
            contact=contact,
            schedule_enabled=schedule_enabled,
            send_time=send_time,
            timezone_name=timezone_name,
        )
        return jsonify({"ok": True, "contacts": updated, "categories": store_available_categories()})
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.get("/api/preview/send-plan")
def preview_send_plan():
    try:
        storage_dir = resolve_storage_dir()
        bulletin, candidate_urls = load_latest_bulletin(storage_dir)
        if not bulletin:
            return jsonify({"ok": False, "message": "No latest bulletin available."}), 404

        contacts = store_list_contact_profiles()
        results: List[Dict[str, Any]] = []
        for contact in contacts:
            number = str(contact.get("number", ""))
            categories = [str(c) for c in contact.get("categories", [])]
            preview = build_recipient_send_preview(bulletin, categories)
            results.append(
                {
                    "number": number,
                    "categories": categories,
                    "schedule_enabled": bool(contact.get("schedule_enabled", False)),
                    "send_time": str(contact.get("send_time", "09:00")),
                    "timezone": str(contact.get("timezone", "Australia/Melbourne")),
                    "last_sent_local_date": str(contact.get("last_sent_local_date", "")),
                    **preview,
                }
            )

        return jsonify(
            {
                "ok": True,
                "total_contacts": len(contacts),
                "candidate_url_count": len(candidate_urls),
                "contacts": results,
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/run")
def run_daily_job():
    now = datetime.now(timezone.utc).isoformat()
    print(f"Received /run request at {now}", flush=True)
    required_token = os.environ.get("RUN_TOKEN")
    if required_token:
        provided = request.headers.get("X-Job-Token", "")
        if provided != required_token:
            return jsonify({"ok": False, "message": "Unauthorized"}), 401
    ok, message = run_job()
    status = 200 if ok else 500
    return jsonify({"ok": ok, "message": message}), status


@app.post("/generate")
def run_generate_only_job():
    now = datetime.now(timezone.utc).isoformat()
    print(f"Received /generate request at {now}", flush=True)
    required_token = os.environ.get("RUN_TOKEN")
    if required_token:
        provided = request.headers.get("X-Job-Token", "")
        if provided != required_token:
            return jsonify({"ok": False, "message": "Unauthorized"}), 401
    ok, message = run_generate_job()
    status = 200 if ok else 500
    return jsonify({"ok": ok, "message": message}), status


@app.get("/api/diagnostics/data-centers")
def diagnose_data_centers():
    """No-send diagnostic: fetch/classify pipeline and report Data Center candidates."""
    try:
        if not os.getenv("OPENAI_API_KEY"):
            return jsonify({"ok": False, "message": "Missing OPENAI_API_KEY"}), 500

        sources = read_sources("rss_sources.yaml")
        items = [enrich_item(i) for i in fetch_items(sources)]
        now_utc = datetime.now(timezone.utc)
        recent = filter_recent(items, now_utc)
        deduped = dedupe_items(recent)

        client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        classified, _audited = classify_items_for_relevance(client, deduped)
        ranked = rank_items(classified)
        prioritized = apply_priority_assessment(ranked)
        clustered = cluster_items(prioritized)

        storage_dir = resolve_storage_dir()
        sent_story_hashes = set(load_sent_story_hashes(storage_dir))
        fresh = [i for i in clustered if i.story_hash not in sent_story_hashes]
        selected = select_priority_items(fresh)

        dc_in_classified = [i for i in classified if "Data Centers/AI" in (i.final_categories or [])]
        dc_in_prioritized = [i for i in prioritized if "Data Centers/AI" in (i.final_categories or [])]
        dc_in_selected = [i for i in selected if "Data Centers/AI" in (i.final_categories or [])]

        def serialize(items: List[Any], limit: int = 12) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            for item in items[:limit]:
                out.append(
                    {
                        "source": item.source,
                        "title": item.title,
                        "url": item.url,
                        "category": item.category,
                        "final_categories": item.final_categories or [],
                        "priority_tier": item.priority_tier,
                        "priority_score": item.priority_score,
                        "category_validation_notes": item.category_validation_notes,
                    }
                )
            return out

        return jsonify(
            {
                "ok": True,
                "counts": {
                    "sources": len(sources),
                    "fetched": len(items),
                    "recent": len(recent),
                    "deduped": len(deduped),
                    "classified": len(classified),
                    "prioritized": len(prioritized),
                    "clustered": len(clustered),
                    "fresh": len(fresh),
                    "selected": len(selected),
                    "dc_in_classified": len(dc_in_classified),
                    "dc_in_prioritized": len(dc_in_prioritized),
                    "dc_in_selected": len(dc_in_selected),
                },
                "dc_candidates": {
                    "selected": serialize(dc_in_selected),
                    "prioritized": serialize(dc_in_prioritized),
                    "classified": serialize(dc_in_classified),
                },
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/twilio/inbound")
def twilio_inbound():
    # Inbound webhook is intentionally a no-op: do not auto-reply with latest bulletin.
    return Response("<Response/>", status=200, mimetype="text/xml")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
