/* 接龙采购统计台 · 支局填报页脚本 */
(() => {
  'use strict';

  const token = window.__BRANCH_TOKEN__;
  const heroEl = document.getElementById('submit-hero');
  const mainEl = document.getElementById('submit-main');
  const campaignEl = document.getElementById('submit-campaign');
  const heroFootEl = document.getElementById('submit-hero-foot');
  const toastRoot = document.getElementById('toast-root');

  let S = null;
  let editingId = null;

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function icon(name, cls = '') {
    return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function fmtQty(value) {
    const num = Number(value || 0);
    if (!Number.isFinite(num)) return '0';
    return Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/\.?0+$/, '');
  }

  function fmtDateTime(value, withYear = false) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    const options = { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false };
    if (withYear) options.year = 'numeric';
    return date.toLocaleString('zh-CN', options);
  }

  function fmtMoney(value) {
    const num = Number(value || 0);
    if (!Number.isFinite(num)) return '¥0';
    return '¥' + num.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }

  function pill(type, text) {
    return `<span class="pill pill-${esc(type)}"><span class="dot"></span>${esc(text)}</span>`;
  }

  function toast(message, type = 'success') {
    if (!toastRoot) return;
    const iconName = type === 'error' ? 'alert' : type === 'warn' ? 'alert' : type === 'info' ? 'info' : 'check';
    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    el.innerHTML = `${icon(iconName)}<span>${esc(message)}</span>`;
    toastRoot.appendChild(el);
    requestAnimationFrame(() => el.classList.add('is-show'));
    window.setTimeout(() => {
      el.classList.remove('is-show');
      window.setTimeout(() => el.remove(), 280);
    }, 3400);
  }

  async function api(url, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body && typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
    if (opts.body) opts.headers['Content-Type'] = 'application/json';
    const response = await fetch(url, opts);
    let payload = null;
    try { payload = await response.json(); } catch (err) { /* ignore */ }
    if (!response.ok || !payload || payload.ok === false) {
      const error = new Error((payload && payload.error) || `请求失败（${response.status}）`);
      error.status = response.status;
      error.data = payload || {};
      throw error;
    }
    return payload;
  }

  async function loadState() {
    try {
      const payload = await api(`/api/submit/${encodeURIComponent(token)}`);
      S = payload.state;
      renderHeader();
      renderMain();
      return true;
    } catch (err) {
      mainEl.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">${icon('alert')}</div>
          <h3>暂时读不到填报信息</h3>
          <p>${esc(err.message || '网络异常')}</p>
          <button class="btn btn-primary" type="button" data-action="retry-load">${icon('refresh')} 重新加载</button>
        </div>`;
      return false;
    }
  }

  function renderHeader() {
    if (!S) return;
    const campaign = S.campaign;
    const open = campaign.status === 'open';
    document.title = `${S.branch.name} · 接龙填报`;
    if (campaignEl) campaignEl.textContent = `${campaign.name} · 截止 ${campaign.deadline || '未填写'}`;
    if (heroFootEl) {
      heroFootEl.innerHTML = `
        <span class="hero-status ${open ? 'is-open' : 'is-closed'}">${open ? '收集中' : '已结束'}</span>
        <span class="submit-est">本支局已提交 ${S.chains.length} 条接龙</span>`;
    }
  }

  function chainStatus(chain) {
    if (!chain.included) return { type: 'muted', label: '未计入' };
    if (chain.review_status === 'reviewed') return { type: 'ok', label: '已核对' };
    if (chain.parse_status === 'error') return { type: 'error', label: '解析失败' };
    if (chain.parse_status === 'review') return { type: 'warn', label: '有提示' };
    return { type: 'ok', label: '已识别' };
  }

  function parsedLinesHtml(chain) {
    const lines = chain.parsed?.lines || [];
    const excluded = chain.parsed?.excluded_first_line;
    const excludedNote = excluded
      ? `<div class="line-excluded-note">${icon('info')}<span>第 ${esc(excluded.line_no ?? 1)} 条订单已按示例处理移除，不计入统计${excluded.person ? `（${esc(excluded.person)}）` : ''}。</span></div>`
      : '';
    if (!lines.length) {
      if (excludedNote) {
        return `${excludedNote}<div class="line-warning">${icon('alert')}<span>移除第1条示例订单后，没有剩余订单。</span></div>`;
      }
      return `<div class="line-warning">${icon('alert')}<span>没有识别到订单。请检查粘贴的是不是“1. 张三 虾仁1份”这样的编号接龙。</span></div>`;
    }
    return `${excludedNote}<div class="parsed-lines">${lines.map((line) => {
      const items = line.items || [];
      const warnings = line.warnings || [];
      const label = line.status === 'ok' ? '正常' : line.status === 'review' ? '有提示' : '未识别';
      const chips = items.map((item) => `
        <span class="item-chip ${item.needs_review ? 'is-flagged' : ''}" title="${esc(item.note || '')}">
          ${esc(item.product_name)} <strong>${fmtQty(item.qty)}${esc(item.unit)}</strong>
        </span>`).join('');
      return `
        <div class="parsed-line ${esc(line.status)}">
          <div class="parsed-line-head">
            <strong><span class="line-no">${esc(line.line_no)}.</span>${esc(line.person)}</strong>
            <span class="line-status">${label}</span>
          </div>
          ${items.length ? `<div class="item-chips">${chips}</div>` : `<div class="line-raw">${esc(line.order_text || '未识别到订单内容')}</div>`}
          ${warnings.map((warning) => `<div class="line-warning">${icon('alert')}<span>${esc(warning)}</span></div>`).join('')}
          <div class="line-raw">原文：${esc(line.raw)}</div>
        </div>`;
    }).join('')}</div>`;
  }

  function renderMain() {
    if (!S) return;
    const campaign = S.campaign;
    const open = campaign.status === 'open';
    const chains = S.chains;
    const editing = editingId ? chains.find((chain) => Number(chain.id) === Number(editingId)) : null;
    if (editingId && !editing) editingId = null;

    const completeSub = S.is_complete
      ? `已交齐${S.completed_at ? ` · ${fmtDateTime(S.completed_at)}` : ''}`
      : (chains.length ? `已提交 ${chains.length} 条接龙，确认全部群都交完后请点击右侧按钮` : '还没有提交接龙');
    const completeButton = open
      ? (S.is_complete
        ? `<button class="btn" type="button" data-action="toggle-complete" data-complete="0">取消交齐</button>`
        : `<button class="btn btn-primary" type="button" data-action="toggle-complete" data-complete="1" ${chains.length ? '' : 'disabled title="请先提交至少一条接龙"'}>${icon('check')} 标记本支局已交齐</button>`)
      : '';

    const completeCard = `
      <section class="complete-card ${S.is_complete ? 'is-complete' : ''}">
        <div class="complete-main">
          <div class="complete-icon">${icon(S.is_complete ? 'check' : 'layers')}</div>
          <div>
            <h2 class="complete-title">${S.is_complete ? '本支局已交齐' : `已提交 ${chains.length} 条接龙`}</h2>
            <p class="complete-sub">${esc(completeSub)}</p>
          </div>
        </div>
        ${completeButton}
      </section>`;

    const closedBanner = !open
      ? `<div class="closed-banner">${icon('clock')}<span>本期接龙已结束，当前页面仅供查看，不能新增、更新或删除接龙。如需补报，请联系管理员重新开放。</span></div>`
      : '';
    const aiReady = !S.ai || S.ai.configured !== false;
    const aiWarning = aiReady ? '' : `
      <div class="callout callout-warn branch-ai-warning">
        <div class="callout-icon">${icon('alert')}</div>
        <div class="callout-body">
          <div class="callout-title">AI 识别暂不可用</div>
          <div class="callout-text">DeepSeek API Key 尚未配置，暂时不能识别新的接龙。请联系管理员配置后重试。</div>
        </div>
      </div>`;

    const productTotals = S.product_totals || [];
    const includedCount = S.included_chain_count ?? chains.filter((chain) => chain.included).length;
    const pendingCount = S.pending_chain_count ?? chains.filter((chain) => chain.pending).length;
    const excludedCount = chains.length - includedCount;
    const productRows = productTotals.map((item) => {
      const priced = item.price !== null && item.price !== undefined;
      return `
        <div class="branch-product-row">
          <span class="branch-product-name">${esc(item.name)}</span>
          <span class="branch-product-qty"><strong>${fmtQty(item.qty)}</strong><small>${esc(item.unit)}</small></span>
          <span class="branch-product-amount ${priced ? '' : 'is-unpriced'}">${priced ? fmtMoney(item.amount) : '—'}</span>
        </div>`;
    }).join('');
    const totalNotes = [];
    if (excludedCount > 0) totalNotes.push(`有 ${excludedCount} 条接龙未计入本合计。`);
    if (pendingCount > 0) totalNotes.push(`有 ${pendingCount} 条接龙带核对提示，合计按当前识别结果计算。`);
    if (S.pricing_complete === false) totalNotes.push('有商品未填写会员价，金额显示为“—”。');
    const totalsCard = productTotals.length ? `
      <section class="card branch-totals-card" id="branch-totals">
        <div class="branch-totals-head">
          <div class="branch-totals-title">
            <span class="eyebrow">本支局合计</span>
            <h2>商品数量与金额</h2>
            <p>计入 ${includedCount} 条接龙${chains.length > includedCount ? `（共 ${chains.length} 条）` : ''} · 按会员价估算</p>
          </div>
          <div class="branch-totals-side">
            <span>参考金额</span>
            <strong>${S.pricing_complete === false ? '部分未计价' : fmtMoney(S.total_amount)}</strong>
            ${open ? `<a class="btn btn-xs" href="#submit-form-card">${icon('edit')} 去填报</a>` : ''}
          </div>
        </div>
        <div class="branch-product-list">
          <div class="branch-product-row branch-product-head">
            <span>商品</span><span>数量</span><span>金额</span>
          </div>
          ${productRows}
        </div>
        ${totalNotes.length ? `
          <div class="branch-totals-notes">
            ${totalNotes.map((note) => `<div class="branch-totals-note">${icon('alert', 'sm')}<span>${esc(note)}</span></div>`).join('')}
          </div>` : ''}
      </section>` : '';

    const newLabelValue = editing ? editing.label : '';
    const rawValue = editing ? editing.raw_text : '';
    const formCard = open ? `
      <section class="card" id="submit-form-card">
        <div class="card-head">
          <div>
            <h2>${editing ? '更新接龙' : '粘贴一条完整接龙'}</h2>
            <p>${editing ? '把最新版本的完整接龙粘贴进来，DeepSeek AI 会重新识别并用这次内容替换原记录。' : '从微信群里复制整个接龙内容，粘贴到下面。DeepSeek AI 会直接识别成员、商品和数量，通常需要几秒钟。'}</p>
          </div>
        </div>
        ${editing ? `
          <div class="editing-banner">
            <span>正在更新：${esc(editing.label)}。保存后会生成新版本，旧版本自动保留。</span>
            <button class="link-btn" type="button" data-action="cancel-edit">取消更新</button>
          </div>` : ''}
        <form class="submit-form" data-form="save-chain">
          <div class="field">
            <label for="submit-label">群名称 / 接龙名称</label>
            <input id="submit-label" class="input" name="label" maxlength="80" value="${esc(newLabelValue)}"
              placeholder="例如：客户群A（不填会自动命名为“接龙1”）" autocomplete="off">
          </div>
          <div class="field">
            <label for="submit-raw">完整接龙内容</label>
            <textarea id="submit-raw" class="textarea" name="raw_text" placeholder="将微信群里的完整接龙复制到这里，例如：&#10;1. 张三 虾仁1份&#10;2. 李四 锅饼2" required>${esc(rawValue)}</textarea>
            <div class="hint">同一个群有新增或修改时，请更新已有接龙，不要重复新增。平台会按最新完整内容替换旧版本。</div>
          </div>
          <div class="submit-form-actions">
            <button class="btn btn-primary" type="submit" id="submit-save-btn" ${aiReady ? '' : 'disabled title="DeepSeek API Key 未配置"'}>
              ${icon('check')} ${editing ? 'AI重新识别并更新' : 'AI识别并保存接龙'}
            </button>
            ${editing ? `<button class="btn" type="button" data-action="cancel-edit">取消</button>` : ''}
            <span class="hint">同一个支局可以提交多条来自不同群的接龙</span>
          </div>
        </form>
        <div class="submit-hint">
          ${icon('info')}
          <span>提交后会直接调用 DeepSeek AI 识别整条接龙。识别完成后可以在下方“查看识别结果与提示”里检查商品、数量和待核对项。</span>
        </div>
      </section>` : '';

    const chainCards = chains.length ? chains.map((chain) => {
      const status = chainStatus(chain);
      const issues = chain.parsed?.issues || [];
      const issue = issues[0]?.message || '';
      const isSupplement = chain.entry_type === 'supplement';
      const badges = [pill(status.type, status.label)];
      if (isSupplement) badges.push(pill('info', '管理员补充'));
      if (chain.duplicate_alert) badges.push(pill('error', '内容重复'));
      return `
        <article class="chain-card submit-chain-card ${chain.included ? '' : 'is-excluded'}">
          <div class="chain-top">
            <div class="chain-title-wrap">
              <span class="eyebrow">本支局接龙</span>
              <h3>${esc(chain.label)}</h3>
            </div>
            <div class="chain-badges">${badges.join('')}</div>
          </div>
          <div class="chain-meta">
            <span>${icon('layers', 'sm')} 第 ${chain.version} 版</span>
            <span>${icon('users', 'sm')} ${chain.people_count} 人</span>
            <span>${icon('box', 'sm')} ${chain.item_count} 项</span>
            <span>${icon('clock', 'sm')} ${fmtDateTime(chain.updated_at)}</span>
          </div>
          ${issue ? `<div class="chain-issue">${icon('alert')}<span>${esc(issue)}</span></div>` : ''}
          <details class="fold">
            <summary>查看识别结果与提示</summary>
            <div class="fold-body">${parsedLinesHtml(chain)}</div>
          </details>
          <div class="chain-actions">
            <span class="muted" style="font-size:11px">最近更新 ${fmtDateTime(chain.updated_at)}</span>
            ${open && !isSupplement ? `
              <div class="chain-action-left">
                <button class="btn btn-sm" type="button" data-action="edit-chain" data-chain-id="${chain.id}">
                  ${icon('edit')} 更新
                </button>
                <button class="btn btn-sm btn-danger-ghost" type="button" data-action="delete-chain" data-chain-id="${chain.id}">
                  ${icon('trash')} 删除
                </button>
              </div>` : ''}
            ${isSupplement ? '<span class="muted" style="font-size:11px">补充订单由管理员维护</span>' : ''}
          </div>
        </article>`;
    }).join('') : `<div class="chain-empty">还没有提交接龙。每个客户群提交一条，平台会自动合并到本支局。</div>`;

    mainEl.innerHTML = `
      ${closedBanner}
      ${aiWarning}
      ${completeCard}
      ${totalsCard}
      ${formCard}
      <div class="submit-section-head">
        <div>
          <h2>本支局已提交的接龙</h2>
          <p>一个支局可以有多条接龙；同一个群更新内容时请使用“更新”。</p>
        </div>
        <span class="section-side">共 ${chains.length} 条</span>
      </div>
      <div class="submit-chain-grid">${chainCards}</div>`;

    if (editing) {
      const raw = document.getElementById('submit-raw');
      if (raw) {
        window.setTimeout(() => {
          document.getElementById('submit-form-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          raw.focus({ preventScroll: true });
        }, 40);
      }
    }
  }

  async function setComplete(complete) {
    if (complete) {
      const pending = S.chains.filter((chain) => chain.pending).length;
      if (pending > 0) {
        const confirmed = window.confirm(`本支局还有 ${pending} 条接龙带核对提示。仍要标记为已交齐吗？管理员之后仍可核对。`);
        if (!confirmed) return;
      }
    }
    const payload = await api(`/api/submit/${encodeURIComponent(token)}/complete`, {
      method: 'POST', body: { complete },
    });
    await loadState();
    toast(payload.is_complete ? '已标记本支局交齐' : '已取消交齐标记');
  }

  async function saveChain(form) {
    if (!S || S.campaign.status !== 'open') return;
    const labelInput = form.querySelector('[name="label"]');
    const rawInput = form.querySelector('[name="raw_text"]');
    const label = labelInput.value.trim();
    const rawText = rawInput.value;
    if (!rawText.trim()) throw new Error('请先粘贴接龙内容');
    const chainId = editingId ? Number(editingId) : undefined;
    const body = { label, raw_text: rawText };
    if (chainId) body.chain_id = chainId;
    let payload;
    try {
      payload = await api(`/api/submit/${encodeURIComponent(token)}/chains`, { method: 'POST', body });
    } catch (err) {
      if (!chainId && err.data && err.data.code === 'duplicate_content') {
        const existing = err.data.existing_label || '已有接龙';
        const confirmed = window.confirm(
          `检测到与“${existing}”已提交的接龙内容完全相同，可能是重复提交。\n\n点击“确定”仍作为新接龙保存；点击“取消”返回，可改用原接龙的“更新”。`
        );
        if (!confirmed) return;
        payload = await api(`/api/submit/${encodeURIComponent(token)}/chains`, { method: 'POST', body: { ...body, force: true } });
      } else if (err.data && err.data.code === 'label_exists') {
        throw new Error('这个群名称已经有接龙了，请在下方找到对应的接龙并点“更新”，不要重复新增');
      } else {
        if (err.status === 403 || (err.data && err.data.code === 'campaign_closed')) {
          await loadState();
        }
        throw err;
      }
    }
    editingId = null;
    await loadState();
    const message = payload?.message || '接龙已保存';
    const parseFailed = payload?.chain?.parse_status === 'error';
    toast(message, parseFailed ? 'warn' : (/没有变化/.test(message) ? 'info' : 'success'));
    if (parseFailed) {
      toast('AI 识别没有成功，接龙原文已保存，管理员可以在“接龙记录”里重新识别', 'error');
    }
    if (payload?.chain?.duplicate_alert) {
      toast('提示：本支局内检测到内容相同的接龙，管理员会核对是否重复', 'warn');
    }
  }

  document.addEventListener('click', async (event) => {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl) return;
    const action = actionEl.dataset.action;
    if (action === 'retry-load') { loadState(); return; }
    if (action === 'cancel-edit') {
      editingId = null;
      renderMain();
      return;
    }
    if (action === 'edit-chain') {
      editingId = Number(actionEl.dataset.chainId);
      renderMain();
      return;
    }
    if (action === 'delete-chain') {
      const chain = S.chains.find((item) => Number(item.id) === Number(actionEl.dataset.chainId));
      if (!chain) return;
      if (!window.confirm(`确定删除“${chain.label}”这条接龙吗？删除后无法恢复。`)) return;
      try {
        await api(`/api/submit/${encodeURIComponent(token)}/chains/${chain.id}`, { method: 'DELETE' });
        if (editingId === chain.id) editingId = null;
        await loadState();
        toast('接龙已删除');
      } catch (err) {
        toast(err.message || '删除失败', 'error');
      }
      return;
    }
    if (action === 'toggle-complete') {
      try {
        actionEl.disabled = true;
        await setComplete(actionEl.dataset.complete === '1');
      } catch (err) {
        toast(err.message || '操作失败', 'error');
        actionEl.disabled = false;
      }
      return;
    }
  });

  document.addEventListener('submit', async (event) => {
    const form = event.target.closest('form[data-form="save-chain"]');
    if (!form) return;
    event.preventDefault();
    const btn = form.querySelector('button[type="submit"]');
    const originalHtml = btn ? btn.innerHTML : '';
    if (btn) {
      if (btn.classList.contains('is-busy')) return;
      btn.classList.add('is-busy');
      btn.disabled = true;
      btn.innerHTML = `${icon('refresh')} AI 识别中…`;
    }
    try {
      await saveChain(form);
    } catch (err) {
      toast(err.message || '保存失败', 'error');
    } finally {
      if (btn && btn.isConnected) {
        btn.classList.remove('is-busy');
        btn.disabled = false;
        btn.innerHTML = originalHtml;
      }
    }
  });

  loadState();
})();
