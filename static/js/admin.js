/* 接龙采购统计台 · 管理端脚本 */
(() => {
  'use strict';

  const mainEl = document.getElementById('main');
  const modalRoot = document.getElementById('modal-root');
  const toastRoot = document.getElementById('toast-root');
  const VALID_VIEWS = new Set(['overview', 'summary', 'chains', 'branches', 'products']);

  let S = null;
  let lastFocused = null;
  let branchDrag = null;

  // ---------------------------------------------------------------------
  // 基础工具
  // ---------------------------------------------------------------------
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

  function fmtMoney(value) {
    const num = Number(value || 0);
    if (!Number.isFinite(num)) return '¥0';
    return '¥' + num.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }

  function fmtDateTime(value, withYear = false) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    const options = {
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
    };
    if (withYear) options.year = 'numeric';
    return date.toLocaleString('zh-CN', options).replace(/\//g, '/');
  }

  function pill(type, text) {
    return `<span class="pill pill-${esc(type)}"><span class="dot"></span>${esc(text)}</span>`;
  }

  function firstChar(text) {
    const value = String(text || '').trim();
    return value ? Array.from(value)[0] : '支';
  }

  function shareBaseUrl() {
    const base = (S && S.share_base_url) || window.location.origin;
    return String(base).replace(/\/+$/, '');
  }

  function branchUrl(token) {
    return `${shareBaseUrl()}/submit/${encodeURIComponent(token)}`;
  }

  function localAccessHint() {
    if (!['localhost', '127.0.0.1', '::1'].includes(window.location.hostname)) return '';
    const base = shareBaseUrl();
    const localBase = /^(https?:\/\/)?(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(:\d+)?\/?$/i.test(base);
    if (localBase) {
      return `
        <div class="callout callout-info local-access-hint">
          <div class="callout-icon">${icon('info')}</div>
          <div class="callout-body">
            <div class="callout-title">当前是本机访问地址</div>
            <div class="callout-text">自动识别局域网 IP 失败，页面里的填报链接仍是 <strong>127.0.0.1</strong>，只有这台电脑能打开。请用局域网 IP 打开管理端，或设置环境变量 <strong>JIELONG_PUBLIC_BASE_URL</strong> 后重试。</div>
          </div>
        </div>`;
    }
    return `
      <div class="callout callout-info local-access-hint">
        <div class="callout-icon">${icon('info')}</div>
        <div class="callout-body">
          <div class="callout-title">支局链接已自动改用局域网地址</div>
          <div class="callout-text">当前管理端是用本机地址打开的，但每个支局的链接会自动使用 <strong>${esc(base)}</strong>。请让手机连接同一个 Wi-Fi，并确认 Windows 防火墙允许 8000 端口；如果使用端口转发或公网映射，可在环境变量 <strong>JIELONG_PUBLIC_BASE_URL</strong> 中填写外部访问地址。</div>
        </div>
      </div>`;
  }

  function aiUnavailableHint() {
    if (!S || !S.ai || S.ai.configured !== false) return '';
    return `
      <div class="callout callout-danger local-access-hint">
        <div class="callout-icon">${icon('alert')}</div>
        <div class="callout-body">
          <div class="callout-title">DeepSeek AI 识别尚未配置</div>
          <div class="callout-text">新的接龙和“重新解析全部接龙”都会调用 DeepSeek。请在服务器环境变量或本机环境变量中设置 <strong>DEEPSEEK_API_KEY</strong> 后重启服务；否则新接龙会保存为“AI识别失败”。</div>
        </div>
      </div>`;
  }

  function currentView() {
    const hash = (window.location.hash || '').replace(/^#/, '');
    return VALID_VIEWS.has(hash) ? hash : 'overview';
  }

  function pageHead(eyebrow, title, description, actions = '') {
    return `
      <div class="page-head">
        <div>
          <span class="eyebrow">${esc(eyebrow)}</span>
          <h1>${esc(title)}</h1>
          <p>${description}</p>
        </div>
        ${actions ? `<div class="page-actions">${actions}</div>` : ''}
      </div>`;
  }

  function setHash(view) {
    if (currentView() === view) {
      renderView();
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }
    window.location.hash = view;
  }

  // ---------------------------------------------------------------------
  // API 与消息
  // ---------------------------------------------------------------------
  async function api(url, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body && typeof opts.body !== 'string') {
      opts.body = JSON.stringify(opts.body);
    }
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

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (err) { /* fall through */ }
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    let success = false;
    try { success = document.execCommand('copy'); } catch (err) { success = false; }
    textarea.remove();
    return success;
  }

  // ---------------------------------------------------------------------
  // 弹窗
  // ---------------------------------------------------------------------
  function openModal({ title, subtitle = '', body = '', footer = '', wide = false }) {
    lastFocused = document.activeElement;
    modalRoot.innerHTML = `
      <div class="modal-backdrop" data-modal-backdrop>
        <section class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title)}">
          <header class="modal-head">
            <div>
              <h2>${esc(title)}</h2>
              ${subtitle ? `<div class="modal-sub">${subtitle}</div>` : ''}
            </div>
            <button class="modal-close" type="button" data-action="close-modal" aria-label="关闭">
              ${icon('x')}
            </button>
          </header>
          <div class="modal-body">${body}</div>
          ${footer ? `<footer class="modal-foot">${footer}</footer>` : ''}
        </section>
      </div>`;
    document.body.classList.add('modal-open');
    window.setTimeout(() => {
      const focusTarget = modalRoot.querySelector('[autofocus]') || modalRoot.querySelector('input, textarea, select, button');
      if (focusTarget) focusTarget.focus({ preventScroll: true });
    }, 30);
  }

  function closeModal() {
    if (!modalRoot.firstChild) return;
    modalRoot.innerHTML = '';
    document.body.classList.remove('modal-open');
    if (lastFocused && typeof lastFocused.focus === 'function' && document.contains(lastFocused)) {
      lastFocused.focus({ preventScroll: true });
    }
    lastFocused = null;
  }

  // ---------------------------------------------------------------------
  // 状态与加载
  // ---------------------------------------------------------------------
  async function loadState() {
    try {
      const payload = await api('/api/admin/state');
      S = payload.state;
      renderChrome();
      renderView();
      return true;
    } catch (err) {
      if (!S) {
        mainEl.innerHTML = `
          <div class="empty-state">
            <div class="empty-icon">${icon('alert')}</div>
            <h3>暂时打不开统计台</h3>
            <p>${esc(err.message || '网络异常')}</p>
            <button class="btn btn-primary" type="button" data-action="retry-load">${icon('refresh')} 重新加载</button>
          </div>`;
      } else {
        toast(`刷新失败：${err.message}`, 'error');
      }
      return false;
    }
  }

  function renderChrome() {
    if (!S) return;
    const options = S.campaigns.map((campaign) => {
      const suffix = campaign.status === 'closed' ? '（已结束）' : '';
      return `<option value="${campaign.id}" ${Number(campaign.id) === Number(S.campaign.id) ? 'selected' : ''}>${esc(campaign.name + suffix)}</option>`;
    }).join('');
    document.querySelectorAll('#side-campaign-select, #mobile-campaign-select').forEach((select) => {
      select.innerHTML = options;
    });
    document.querySelectorAll('[data-view-link]').forEach((link) => {
      link.classList.toggle('is-active', link.dataset.viewLink === currentView());
    });
    const aiStatus = document.getElementById('side-ai-status');
    if (aiStatus) {
      const ai = S.ai || {};
      const configured = ai.configured !== false;
      aiStatus.classList.toggle('is-off', !configured);
      aiStatus.innerHTML = `<span class="ai-dot"></span><span>${configured ? `AI识别 · ${esc(ai.model || 'deepseek-flash')}` : 'AI识别：未配置'}</span>`;
    }
  }

  function renderView() {
    if (!S) return;
    const view = currentView();
    renderChrome();
    if (view === 'summary') mainEl.innerHTML = renderSummary();
    else if (view === 'chains') mainEl.innerHTML = renderChains();
    else if (view === 'branches') mainEl.innerHTML = renderBranches();
    else if (view === 'products') mainEl.innerHTML = renderProducts();
    else mainEl.innerHTML = renderOverview();
  }

  // ---------------------------------------------------------------------
  // 工作台
  // ---------------------------------------------------------------------
  function branchStatus(branch) {
    if (!branch.chain_count) return { type: 'muted', label: '未提交' };
    if (!branch.complete) return { type: 'warn', label: '未确认交齐' };
    return { type: 'ok', label: '已交齐' };
  }

  function chainStatus(chain) {
    if (!chain.included) return { type: 'muted', label: '未计入' };
    if (chain.review_status === 'reviewed') return { type: 'ok', label: '已核对' };
    if (chain.parse_status === 'error') return { type: 'error', label: '解析失败' };
    if (chain.parse_status === 'review') return { type: 'warn', label: '待核对' };
    return { type: 'ok', label: '已识别' };
  }

  function chainFilterKey(chain) {
    if (!chain.included) return 'excluded';
    if (chain.pending) return 'pending';
    if (chain.review_status === 'reviewed') return 'reviewed';
    if (chain.parse_status === 'ok') return 'normal';
    return 'pending';
  }

  function renderOverview() {
    const campaign = S.campaign;
    const stats = S.stats;
    const isOpen = campaign.status === 'open';
    const percent = stats.branch_total ? Math.round((stats.completed_branches / stats.branch_total) * 100) : 0;

    const statCards = [
      {
        label: '接龙总数', value: String(stats.chain_total), sub: '已计入汇总 ' + stats.included_chains + ' 条',
        iconName: 'layers', tone: '',
      },
      {
        label: '订单项次', value: String(stats.item_count), sub: '已计入的商品明细行',
        iconName: 'box', tone: '',
      },
      {
        label: '参考金额', value: fmtMoney(stats.total_amount), sub: '按会员价估算，仅供参考',
        iconName: 'chart', tone: '', money: true,
      },
      {
        label: '待核对', value: String(stats.pending_chains),
        sub: stats.pending_chains ? '带提示的接龙，建议核对' : '当前没有待核对',
        iconName: 'alert', tone: stats.pending_chains ? 'is-warn' : '',
      },
    ].map((item) => `
      <div class="stat-card ${item.tone}">
        <div class="stat-icon">${icon(item.iconName)}</div>
        <div>
          <div class="stat-label">${esc(item.label)}</div>
          <div class="stat-value ${item.money ? 'money' : ''}">${esc(item.value)}</div>
          <div class="stat-sub">${esc(item.sub)}</div>
        </div>
      </div>`).join('');

    const branchCards = S.branches.length ? S.branches.map((branch) => {
      const status = branchStatus(branch);
      const pending = branch.pending_count ? ` · <span class="branch-pending">${branch.pending_count} 条待核对</span>` : '';
      const meta = branch.chain_count ? `${branch.chain_count} 条接龙${pending}` : '等待负责人提交';
      const last = branch.last_submit ? `最近更新 ${fmtDateTime(branch.last_submit)}` : '打开下方链接即可开始';
      return `
        <article class="branch-card ${branch.pending_count ? 'has-pending' : ''}">
          <span class="pill pill-${status.type}"><span class="dot"></span>${esc(status.label)}</span>
          <div class="branch-head">
            <div class="branch-avatar">${esc(firstChar(branch.name))}</div>
            <div class="branch-info">
              <h3 class="branch-name">${esc(branch.name)}</h3>
              <div class="branch-meta">${meta}</div>
            </div>
          </div>
          <div class="branch-meta" style="margin-top:12px">${esc(last)}</div>
          <div class="branch-actions">
            <button class="btn btn-sm" type="button" data-action="copy-link" data-token="${esc(branch.token)}">
              ${icon('copy')} 复制链接
            </button>
            <a class="btn btn-sm btn-ghost" target="_blank" rel="noopener" href="${esc(branchUrl(branch.token))}">
              ${icon('external')} 打开填报页
            </a>
          </div>
        </article>`;
    }).join('') : '';

    const attentionChains = S.chains.filter((chain) => chain.pending || chain.duplicate_alert);
    const attentionPreview = attentionChains.slice(0, 5);
    const attention = attentionChains.length ? `
      <section class="section">
        <div class="callout callout-warn">
          <div class="callout-icon">${icon('alert')}</div>
          <div class="callout-body">
            <div class="callout-title">有 ${attentionChains.length} 条接龙需要留意</div>
            <div class="callout-text">带提示的数量已暂计入汇总，正式使用前建议核对。重复内容也在这里提示。</div>
            <div class="attention-list">
              ${attentionPreview.map((chain) => `
                <div class="attention-item">
                  <div class="attention-main">
                    <strong>${esc(chain.branch_name)}</strong>
                    <span>${esc(chain.label)}</span>
                    ${chain.duplicate_alert ? pill('error', '疑似重复') : ''}
                    ${chain.pending ? pill('warn', `${chain.warning_count} 项提示`) : ''}
                  </div>
                  <button class="link-btn" type="button" data-action="chain-detail" data-chain-id="${chain.id}">查看</button>
                </div>`).join('')}
              ${attentionChains.length > attentionPreview.length ? `<div class="callout-text">另有 ${attentionChains.length - attentionPreview.length} 条，请到“接龙记录”查看。</div>` : ''}
            </div>
          </div>
          <a class="btn btn-sm" href="#chains">去核对</a>
        </div>
      </section>` : '';

    const branchesBlock = S.branches.length ? `
      <section class="section">
        <div class="section-head">
          <div>
            <h2>支局提交进度</h2>
            <p>每个支局一个固定入口，支局下可以提交多条群接龙。</p>
          </div>
          <div class="section-side">已交齐 ${stats.completed_branches} / ${stats.branch_total} 个支局</div>
        </div>
        <div class="branch-grid">${branchCards}</div>
      </section>` : `
      <section class="section">
        <div class="empty-state">
          <div class="empty-icon">${icon('building')}</div>
          <h3>先添加一个支局</h3>
          <p>添加支局后，系统会为它生成一个固定的填报链接，可以直接发到微信群里。</p>
          <a class="btn btn-primary" href="#branches">${icon('plus')} 去添加支局</a>
        </div>
      </section>`;

    return `
      ${localAccessHint()}
      ${aiUnavailableHint()}
      <section class="hero">
        <div class="hero-main">
          <div class="hero-kicker">
            <span class="eyebrow-light">CURRENT CAMPAIGN</span>
            <span class="hero-status ${isOpen ? 'is-open' : 'is-closed'}">${isOpen ? '收集中' : '已结束'}</span>
          </div>
          <h1>${esc(campaign.name)}</h1>
          <div class="hero-meta">
            <span>${icon('calendar')} 截止 ${esc(campaign.deadline || '未填写')}</span>
            <span>${icon('building')} ${stats.branch_total} 个支局</span>
            <span>${icon('check')} 已交齐 ${stats.completed_branches} 个</span>
          </div>
          <div class="hero-actions">
            <button class="btn btn-light" type="button" data-action="open-campaign-modal">
              ${icon('edit')} 编辑活动
            </button>
            <button class="btn ${isOpen ? 'btn-light-ghost' : 'btn-light'}" type="button" data-action="toggle-campaign-status">
              ${icon(isOpen ? 'clock' : 'refresh')} ${isOpen ? '结束收集' : '重新开放'}
            </button>
          </div>
        </div>
        <div class="hero-progress">
          <div class="progress-ring" style="--progress:${percent}%">
            <div class="progress-ring-inner">
              <strong>${stats.completed_branches}<span>/${stats.branch_total}</span></strong>
              <small>已交齐支局</small>
            </div>
          </div>
        </div>
      </section>

      <div class="stats-grid">${statCards}</div>
      ${attention}
      ${branchesBlock}

      <div class="overview-bottom">
        <div class="info-card">
          <div class="info-card-icon">${icon('send')}</div>
          <div>
            <h3>把链接发到微信群里</h3>
            <p>把支局的专属链接发给负责人，打开后直接粘贴接龙即可，不用注册账号。复制链接后可以在微信里直接打开。</p>
          </div>
        </div>
        <div class="info-card">
          <div class="info-card-icon">${icon('layers')}</div>
          <div>
            <h3>一个支局，多条接龙</h3>
            <p>同一个支局的不同群分别新增；同一个群有更新时，请点原接龙上的“更新”，平台会用最新内容替换，不会重复累计。</p>
          </div>
        </div>
      </div>`;
  }

  // ---------------------------------------------------------------------
  // 统计汇总
  // ---------------------------------------------------------------------
  function pendingCellSet() {
    const productIndex = new Map();
    S.products.forEach((product, index) => productIndex.set(Number(product.id), index));
    const flagged = new Set();
    for (const chain of S.chains) {
      if (!chain.included || !chain.pending) continue;
      for (const line of chain.parsed?.lines || []) {
        for (const item of line.items || []) {
          if (!item.needs_review) continue;
          const index = productIndex.get(Number(item.product_id));
          if (index !== undefined) flagged.add(`${chain.branch_id}:${index}`);
        }
      }
    }
    return flagged;
  }

  function renderSummary() {
    const products = S.products;
    const rows = S.summary.rows;
    const pending = S.stats.pending_chains;
    const productTotals = S.summary.product_totals || products.map((product, index) => ({
      product_id: product.id,
      name: product.name,
      unit: product.order_unit,
      qty: S.summary.totals?.[index] ?? 0,
      amount: 0,
      item_count: 0,
      branch_count: 0,
    }));
    const actions = `
      <button class="btn" type="button" data-action="reload-state">${icon('refresh')} 刷新</button>
      <a class="btn btn-primary" href="/export.xlsx">${icon('download')} 导出 Excel</a>`;
    let body = '';
    if (!products.length) {
      body = `
        <div class="empty-state">
          <div class="empty-icon">${icon('box')}</div>
          <h3>还没有商品</h3>
          <p>先到“商品设置”里添加本期优惠购的商品，再接龙统计。</p>
          <a class="btn btn-primary" href="#products">${icon('plus')} 去添加商品</a>
        </div>`;
    } else if (!rows.length) {
      body = `
        <div class="empty-state">
          <div class="empty-icon">${icon('building')}</div>
          <h3>还没有支局</h3>
          <p>添加支局之后，这里会显示每个支局对每种商品的购买数量。</p>
          <a class="btn btn-primary" href="#branches">${icon('plus')} 去添加支局</a>
        </div>`;
    } else {
      const flaggedCells = pendingCellSet();
      const headers = products.map((product) => `
        <th>
          <span class="matrix-product">
            <span>${esc(product.name)}</span>
            <small>${esc(product.order_unit)}</small>
          </span>
        </th>`).join('');
      const rowHtml = rows.map((row, rowIndex) => {
        const cells = row.cells.map((qty, index) => {
          const flagged = flaggedCells.has(`${row.branch_id}:${index}`);
          return `
            <td>
              <button class="qty-cell ${Number(qty) ? '' : 'is-zero'}" type="button"
                data-action="cell-detail" data-branch-id="${row.branch_id}" data-product-index="${index}"
                title="点击查看订单来源">
                ${fmtQty(qty)}${flagged ? '<span class="cell-flag" title="含待核对项"></span>' : ''}
              </button>
            </td>`;
        }).join('');
        return `
          <tr data-summary-row="${rowIndex}" data-search="${esc(row.branch_name.toLowerCase())}" class="${row.pending_count ? 'row-warn' : ''}">
            <td class="sticky-col branch-cell">
              ${esc(row.branch_name)}
              <span class="branch-sub">${row.complete ? '已确认交齐' : (row.chain_count ? '未确认交齐' : '未提交')}${row.pending_count ? ` · ${row.pending_count} 条待核对` : ''}</span>
            </td>
            ${cells}
            <td class="amount-cell">${fmtMoney(row.amount)}</td>
          </tr>`;
      }).join('');
      const totalCells = S.summary.totals.map((qty, index) =>
        `<td data-total-index="${index}">${fmtQty(qty)}</td>`).join('');
      const productAmountCells = productTotals.map((item, index) =>
        `<td data-product-total-amount-index="${index}">${fmtMoney(item.amount)}</td>`).join('');
      const productTotalCards = productTotals.map((item) => `
        <div class="product-total-card ${Number(item.qty) ? '' : 'is-empty'}">
          <div class="product-total-top">
            <span class="product-total-name">${esc(item.name)}</span>
            <span class="product-total-unit">${esc(item.unit)}</span>
          </div>
          <div class="product-total-number">
            <strong>${fmtQty(item.qty)}</strong><span>${esc(item.unit)}</span>
          </div>
          <div class="product-total-meta">
            ${item.branch_count} 个支局 · ${item.item_count} 项订单${Number(item.amount) ? ` · ${fmtMoney(item.amount)}` : ''}
          </div>
        </div>`).join('');
      const productTotalSection = `
        <section class="product-total-section">
          <div class="section-head">
            <div>
              <h2>商品合计</h2>
              <p>当前活动全部支局、全部计入汇总接龙的每个商品数量。</p>
            </div>
            <div class="section-side">共 ${productTotals.length} 种商品</div>
          </div>
          <div class="product-total-grid">${productTotalCards}</div>
        </section>`;
      const mobileBranchCards = rows.map((row, rowIndex) => {
        const status = row.complete
          ? { type: 'ok', label: '已交齐' }
          : (row.chain_count ? { type: 'warn', label: '未确认交齐' } : { type: 'muted', label: '未提交' });
        const productRows = products.map((product, productIndex) => {
          const qty = Number(row.cells[productIndex] || 0);
          if (!qty) return '';
          const flagged = flaggedCells.has(`${row.branch_id}:${productIndex}`);
          return `
            <button class="mobile-qty-row" type="button" data-action="cell-detail"
              data-branch-id="${row.branch_id}" data-product-index="${productIndex}" title="点击查看订单来源">
              <span class="mobile-qty-name">${esc(product.name)}${flagged ? '<span class="mobile-flag" title="含待核对项"></span>' : ''}</span>
              <span class="mobile-qty-value"><strong>${fmtQty(qty)}</strong><small>${esc(product.order_unit)}</small></span>
            </button>`;
        }).filter(Boolean).join('');
        const sub = row.pending_count
          ? `${row.pending_count} 条待核对`
          : (row.chain_count ? '已汇总订单' : '暂无订单');
        return `
          <article class="mobile-branch-card ${row.pending_count ? 'has-pending' : ''}"
            data-summary-mobile-index="${rowIndex}" data-search="${esc(row.branch_name.toLowerCase())}">
            <div class="mobile-branch-head">
              <div class="mobile-branch-title">
                <strong>${esc(row.branch_name)}</strong>
                <span class="branch-sub">${esc(sub)}</span>
              </div>
              <div class="mobile-branch-side">
                ${pill(status.type, status.label)}
                <span class="mobile-branch-amount">${fmtMoney(row.amount)}</span>
              </div>
            </div>
            <div class="mobile-qty-list">
              ${productRows || `<div class="mobile-qty-empty">暂无已计入的订单</div>`}
            </div>
          </article>`;
      }).join('');

      body = `
        ${productTotalSection}
        <div class="matrix-card">
          <div class="matrix-toolbar">
            <div class="search-box">
              ${icon('search')}
              <input id="summary-search" class="input" type="search" placeholder="搜索支局" autocomplete="off" aria-label="搜索支局">
            </div>
            <span class="toolbar-note">点击数量查看订单来源</span>
          </div>
          <div class="matrix-scroll">
            <table class="matrix">
              <thead>
                <tr>
                  <th class="sticky-col">支局</th>
                  ${headers}
                  <th>金额</th>
                </tr>
              </thead>
              <tbody>${rowHtml}</tbody>
              <tfoot>
                <tr id="summary-totals-row">
                  <td class="sticky-col">合计</td>
                  ${totalCells}
                  <td data-total-amount>${fmtMoney(S.summary.grand_amount)}</td>
                </tr>
                <tr id="summary-product-amounts-row" class="product-amount-row">
                  <td class="sticky-col">商品金额</td>
                  ${productAmountCells}
                  <td>${fmtMoney(S.summary.grand_amount)}</td>
                </tr>
              </tfoot>
            </table>
          </div>
          <div class="mobile-summary-list" id="mobile-summary-list">${mobileBranchCards}</div>
          <div class="matrix-empty hidden" id="matrix-empty">没有找到匹配的支局</div>
          <div class="matrix-note">
            ${icon('info', 'sm')}
            <span>金额按商品会员价估算。带橙色小圆点的条目包含待核对的订单项，正式使用前建议到“接龙记录”处理。</span>
          </div>
        </div>`;
    }

    return `
      ${pageHead(
        'AREA SUMMARY',
        '统计汇总',
        '当前活动下，按“支局 × 商品”汇总的全部接龙；上方先给出每个商品的合计数量，点击矩阵中的任意数量可以下钻查看来源。',
        actions
      )}
      ${pending ? `
        <div class="callout callout-warn" style="margin-bottom:14px">
          <div class="callout-icon">${icon('alert')}</div>
          <div class="callout-body">
            <div class="callout-title">有 ${pending} 条接龙带提示</div>
            <div class="callout-text">这些数量目前按识别结果暂计入汇总。核对或改单后，汇总会自动更新。</div>
          </div>
          <a class="btn btn-sm" href="#chains">去核对</a>
        </div>` : ''}
      ${body}`;
  }

  function applySummaryFilter(rawQuery) {
    if (!S) return;
    const query = String(rawQuery || '').trim().toLowerCase();
    const rows = S.summary.rows || [];
    const products = S.products || [];
    const totals = new Array(products.length).fill(0);
    const productAmounts = new Array(products.length).fill(0);
    let amount = 0;
    let visible = 0;
    rows.forEach((row, index) => {
      const tr = document.querySelector(`[data-summary-row="${index}"]`);
      const mobileCard = document.querySelector(`[data-summary-mobile-index="${index}"]`);
      const match = !query || row.branch_name.toLowerCase().includes(query);
      if (tr) tr.style.display = match ? '' : 'none';
      if (mobileCard) mobileCard.style.display = match ? '' : 'none';
      if (match) {
        visible += 1;
        row.cells.forEach((qty, cellIndex) => {
          const value = Number(qty) || 0;
          totals[cellIndex] += value;
          const rawPrice = products[cellIndex]?.price;
          if (rawPrice !== null && rawPrice !== undefined && rawPrice !== '') {
            const price = Number(rawPrice);
            if (Number.isFinite(price)) productAmounts[cellIndex] += value * price;
          }
        });
        amount += Number(row.amount) || 0;
      }
    });
    totals.forEach((value, index) => {
      const cell = document.querySelector(`[data-total-index="${index}"]`);
      if (cell) cell.textContent = fmtQty(value);
    });
    productAmounts.forEach((value, index) => {
      const cell = document.querySelector(`[data-product-total-amount-index="${index}"]`);
      if (cell) cell.textContent = fmtMoney(value);
    });
    const amountCell = document.querySelector('[data-total-amount]');
    if (amountCell) amountCell.textContent = fmtMoney(amount);
    const empty = document.getElementById('matrix-empty');
    if (empty) empty.classList.toggle('hidden', visible > 0);
  }

  // ---------------------------------------------------------------------
  // 接龙记录
  // ---------------------------------------------------------------------
  function renderChains() {
    const chains = S.chains;
    const actions = `
      <button class="btn" type="button" data-action="reload-state">${icon('refresh')} 刷新</button>
      <a class="btn btn-primary" href="/export.xlsx">${icon('download')} 导出 Excel</a>`;
    if (!chains.length) {
      return `
        ${pageHead('ORDER CHAINS', '接龙记录', '这里保存每个支局提交的每一条接龙，以及解析结果和核对状态。', actions)}
        <div class="empty-state">
          <div class="empty-icon">${icon('list')}</div>
          <h3>还没有接龙记录</h3>
          <p>把支局的填报链接发到微信群里，负责人粘贴接龙后，记录会出现在这里。</p>
          <a class="btn btn-primary" href="#branches">${icon('link')} 查看填报链接</a>
        </div>`;
    }

    const cards = chains.map((chain) => {
      const status = chainStatus(chain);
      const issues = chain.parsed?.issues || [];
      const issue = issues[0]?.message || '';
      const badges = [pill(status.type, status.label)];
      if (chain.entry_type === 'supplement') badges.push(pill('info', '补充订单'));
      if (chain.duplicate_alert) badges.push(pill('error', '疑似重复'));
      if (!chain.included) badges.push(pill('muted', '未计入'));
      return `
        <article class="chain-card ${chain.included ? '' : 'is-excluded'}"
          data-chain-card data-status="${chainFilterKey(chain)}"
          data-entry-type="${esc(chain.entry_type || 'normal')}"
          data-search="${esc(`${chain.branch_name} ${chain.label}`.toLowerCase())}">
          <div class="chain-top">
            <div class="chain-title-wrap">
              <span class="eyebrow">${esc(chain.branch_name)}</span>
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
          <div class="chain-actions">
            <div class="chain-action-left">
              <span class="muted" style="font-size:11px">v${chain.version} · ${fmtDateTime(chain.updated_at)}</span>
            </div>
            <button class="btn btn-sm" type="button" data-action="chain-detail" data-chain-id="${chain.id}">
              查看与核对 ${icon('chevron')}
            </button>
          </div>
        </article>`;
    }).join('');

    return `
      ${pageHead(
        'ORDER CHAINS',
        '接龙记录',
        '每条接龙独立保存，同一支局可以有多条。带提示的记录建议阅读商品解析结果后再决定是否计入。',
        actions
      )}
      <div class="toolbar">
        <div class="search-box">
          ${icon('search')}
          <input id="chain-search" class="input" type="search" placeholder="搜索支局或群名称" autocomplete="off" aria-label="搜索接龙">
        </div>
        <select id="chain-filter" class="select" aria-label="筛选接龙状态">
          <option value="all">全部状态</option>
          <option value="pending">待核对</option>
          <option value="normal">正常</option>
          <option value="reviewed">已核对</option>
          <option value="excluded">未计入</option>
        </select>
        <select id="chain-kind-filter" class="select" aria-label="筛选接龙类型">
          <option value="all">全部类型</option>
          <option value="normal">普通接龙</option>
          <option value="supplement">补充订单</option>
        </select>
        <span class="toolbar-note" id="chain-count">共 ${chains.length} 条接龙</span>
      </div>
      <div class="chain-grid" id="chain-grid">${cards}</div>
      <div class="filter-empty hidden" id="chain-empty">没有符合条件的接龙</div>`;
  }

  function applyChainFilter() {
    const search = document.getElementById('chain-search');
    const filter = document.getElementById('chain-filter');
    const kindFilter = document.getElementById('chain-kind-filter');
    const query = (search?.value || '').trim().toLowerCase();
    const status = filter?.value || 'all';
    const kind = kindFilter?.value || 'all';
    let visible = 0;
    document.querySelectorAll('[data-chain-card]').forEach((card) => {
      const matchesSearch = !query || (card.dataset.search || '').includes(query);
      const matchesStatus = status === 'all' || card.dataset.status === status;
      const matchesKind = kind === 'all' || (card.dataset.entryType || 'normal') === kind;
      const show = matchesSearch && matchesStatus && matchesKind;
      card.hidden = !show;
      if (show) visible += 1;
    });
    const empty = document.getElementById('chain-empty');
    if (empty) empty.classList.toggle('hidden', visible > 0);
    const count = document.getElementById('chain-count');
    if (count) count.textContent = visible === (S?.chains?.length || 0) ? `共 ${visible} 条接龙` : `显示 ${visible} / ${S?.chains?.length || 0} 条`;
  }

  // ---------------------------------------------------------------------
  // 支局管理
  // ---------------------------------------------------------------------
  function renderBranches() {
    const branches = S.branches;
    const addForm = `
      <form class="inline-add" data-form="add-branch">
        <input class="input" name="name" maxlength="80" placeholder="输入支局名称，例如：路南支局" autocomplete="off" required>
        <button class="btn btn-primary" type="submit">${icon('plus')} 添加支局</button>
        <p class="hint">支局名称应唯一且固定。添加后系统会生成专属的固定填报链接，可长期复用。</p>
      </form>`;

    const rows = branches.map((branch) => {
      const status = branchStatus(branch);
      const link = branchUrl(branch.token);
      const disabledDelete = branch.all_chain_count > 0;
      return `
        <div class="manage-row" data-branch-row data-branch-id="${branch.id}">
          <div class="manage-main">
            <div class="manage-title-row">
              <button class="drag-handle" type="button" data-drag-handle aria-label="拖动排序" title="按住拖动调整支局顺序">
                ${icon('grip')}
              </button>
              <div class="manage-name">${esc(branch.name)} ${pill(status.type, status.label)}</div>
            </div>
            <div class="manage-meta">本期 ${branch.chain_count} 条接龙${branch.pending_count ? ` · ${branch.pending_count} 条待核对` : ''}${branch.complete ? ` · 最近交齐 ${fmtDateTime(branch.completed_at)}` : ''}</div>
          </div>
          <div class="manage-link">
            <code class="link-code" title="${esc(link)}">${esc(link)}</code>
            <button class="btn btn-xs" type="button" data-action="copy-link" data-token="${esc(branch.token)}">${icon('copy')} 复制</button>
            <a class="btn btn-xs btn-ghost" target="_blank" rel="noopener" href="${esc(branchUrl(branch.token))}">${icon('external')} 打开</a>
          </div>
          <div class="manage-actions">
            <button class="btn btn-xs" type="button" data-action="open-supplement" data-branch-id="${branch.id}"
              ${S.campaign.status === 'open' ? '' : 'disabled title="本期已结束，请先重新开放收集"'}>${icon('plus')} 补充订单</button>
            <button class="btn btn-xs" type="button" data-action="branch-qr" data-branch-id="${branch.id}">${icon('qr')} 二维码</button>
            <button class="btn btn-xs" type="button" data-action="rename-branch" data-branch-id="${branch.id}">${icon('edit')} 改名</button>
            <button class="btn btn-xs btn-danger-ghost" type="button" data-action="delete-branch" data-branch-id="${branch.id}"
              ${disabledDelete ? 'disabled title="请先删除该支局的历史接龙"' : ''}>${icon('trash')} 删除</button>
          </div>
        </div>`;
    }).join('');

    const base = shareBaseUrl();
    const baseStrip = `
      <div class="branch-base-url">
        <span class="branch-base-label">${icon('link')} 支局链接访问地址</span>
        <code class="link-code" title="${esc(base)}">${esc(base)}</code>
        <button class="btn btn-xs" type="button" data-action="copy-base-url">${icon('copy')} 复制地址</button>
      </div>`;
    return `
      ${pageHead(
        'BRANCH DESK',
        '支局管理',
        '按住支局名称左侧的手柄可拖动调整顺序；这个顺序也会应用到工作台、统计汇总和导出。',
        `<button class="btn" type="button" data-action="reload-state">${icon('refresh')} 刷新</button>`
      )}
      ${localAccessHint()}
      ${baseStrip}
      ${addForm}
      ${branches.length ? `<div class="manage-list">${rows}</div>` : `
        <div class="empty-state">
          <div class="empty-icon">${icon('building')}</div>
          <h3>还没有支局</h3>
          <p>添加本院/本单位的支局后，就可以把专属链接发到微信群中收集接龙。</p>
        </div>`}`;
  }

  // ---------------------------------------------------------------------
  // 商品设置
  // ---------------------------------------------------------------------
  function productRowHtml(product, index) {
    const isNew = !product || !product.id;
    const name = product?.name || '';
    const unit = product?.order_unit || '份';
    const price = product?.price == null ? '' : fmtQty(product.price);
    const spec = product?.spec || '';
    const aliases = product && Array.isArray(product.aliases) ? product.aliases.join('，') : '';
    return `
      <section class="product-row" data-product-row data-product-id="${isNew ? '' : product.id}">
        <input type="hidden" name="aliases" value="${esc(aliases)}">
        <div class="product-row-head">
          <div class="product-index"><span class="num">${index + 1}</span> 商品</div>
          <button class="btn btn-xs btn-danger-ghost" type="button" data-action="remove-product">${icon('trash')} 删除</button>
        </div>
        <div class="product-fields">
          <div class="field">
            <label>商品名称</label>
            <input class="input" name="name" value="${esc(name)}" maxlength="80" placeholder="例如：打手瓜子" autocomplete="off">
          </div>
          <div class="field">
            <label>下单单位</label>
            <input class="input" name="order_unit" value="${esc(unit)}" list="unit-options" maxlength="10" placeholder="份" autocomplete="off">
          </div>
          <div class="field">
            <label>会员价（元）</label>
            <input class="input" name="price" value="${esc(price)}" inputmode="decimal" placeholder="0" autocomplete="off">
          </div>
          <div class="field">
            <label>包装规格</label>
            <input class="input" name="spec" value="${esc(spec)}" maxlength="120" placeholder="例如：3斤 / 1盒" autocomplete="off">
          </div>
        </div>
      </section>`;
  }

  function renderProducts() {
    const products = S.products;
    const actions = `
      <button class="btn" type="button" data-action="reload-state">${icon('refresh')} 刷新</button>
      <button class="btn" type="button" data-action="reparse">${icon('refresh')} 重新解析全部接龙</button>
      <button class="btn btn-primary" type="submit" form="product-form">${icon('check')} 保存商品设置</button>`;
    return `
      ${pageHead(
        'PRODUCT CATALOG',
        '商品设置',
        '商品名称、下单单位、会员价和包装规格用于 AI 识别和统计汇总；商品列顺序就是汇总表的顺序。',
        actions
      )}
      <div class="note-strip">
        ${icon('info')}
        <span>下单单位是统计时的数量单位，例如辣椒酱的规格是“3瓶”，但接龙里通常写“1份”，所以下单单位应填“份”。金额只作为参考，不代表最终结算金额。</span>
      </div>
      <form class="product-form" id="product-form" data-form="save-products">
        <div id="product-rows">${products.map(productRowHtml).join('')}</div>
        <datalist id="unit-options">
          <option value="份"></option><option value="个"></option><option value="盒"></option>
          <option value="瓶"></option><option value="斤"></option><option value="袋"></option>
          <option value="箱"></option><option value="件"></option>
        </datalist>
        <div class="form-bar">
          <button class="btn" type="button" data-action="add-product-row">${icon('plus')} 添加商品</button>
          <button class="btn btn-primary" type="submit">${icon('check')} 保存商品设置</button>
          <span class="form-bar-note">汇总表的商品列顺序与此处一致</span>
        </div>
      </form>
      ${products.length ? '' : `
        <div class="empty-state" style="margin-top:14px">
          <div class="empty-icon">${icon('box')}</div>
          <h3>还没有商品</h3>
          <p>点击“添加商品”，把本期优惠购的商品填进去。</p>
        </div>`}`;
  }

  function renumberProductRows() {
    document.querySelectorAll('[data-product-row]').forEach((row, index) => {
      const num = row.querySelector('.product-index .num');
      if (num) num.textContent = String(index + 1);
    });
  }

  // ---------------------------------------------------------------------
  // 详情弹窗
  // ---------------------------------------------------------------------
  function chainTitle(chain) {
    return `${chain.branch_name} · ${chain.label}`;
  }

  function parsedLinesHtml(chain) {
    const lines = chain.parsed?.lines || [];
    const excluded = chain.parsed?.excluded_first_line;
    const excludedNote = excluded
      ? `<div class="line-excluded-note">${icon('info')}<span>第 ${esc(excluded.line_no ?? 1)} 条订单已按示例处理移除，不计入统计${excluded.person ? `（${esc(excluded.person)}）` : ''}。</span></div>`
      : '';
    if (!lines.length) {
      if (excludedNote) {
        return `${excludedNote}<div class="empty-state" style="padding:24px 16px"><div class="empty-icon">${icon('alert')}</div><h3>没有剩余订单</h3><p>移除第1条示例订单后，这条接龙没有可统计的订单。</p></div>`;
      }
      return `<div class="empty-state" style="padding:24px 16px"><div class="empty-icon">${icon('alert')}</div><h3>没有识别到订单</h3><p>请检查接龙是否包含“1. 张三 虾仁1份”这样的编号行。</p></div>`;
    }
    return `${excludedNote}${lines.map((line, index) => {
      const items = line.items || [];
      const warnings = line.warnings || [];
      const lineLabel = line.status === 'ok' ? '正常' : line.status === 'review' ? '有待核对' : '未识别';
      const needsEdit = line.status !== 'ok' || warnings.length || items.some((item) => item.needs_review);
      const chips = items.map((item) => {
        const showState = item.needs_review || item.product_id == null;
        const counted = Boolean(chain.included) && item.product_id != null;
        return `
        <span class="item-chip ${item.needs_review ? 'is-flagged' : ''}" title="${esc(item.note || '')}">
          ${esc(item.product_name)} <strong>${fmtQty(item.qty)}${esc(item.unit)}</strong>
          ${showState ? `<span class="item-count-state ${counted ? 'is-in' : 'is-out'}">${counted ? '已计入' : '未计入'}</span>` : ''}
        </span>`;
      }).join('');
      const warningHtml = warnings.map((warning) => `
        <div class="line-warning">${icon('alert')}<span>${esc(warning)}</span></div>`).join('');
      const editHtml = needsEdit ? `
        <details class="line-edit">
          <summary>${icon('edit')} 修改本条原文并重新匹配</summary>
          <form class="edit-form" data-form="admin-edit-line" data-chain-id="${chain.id}" data-line-index="${index}">
            <div class="field">
              <label>本条原文</label>
              <textarea class="textarea code-like" name="raw" rows="2" required>${esc(line.raw || '')}</textarea>
            </div>
            <div class="line-edit-actions">
              <span class="line-edit-hint">只重新匹配这一条，不改动其他订单</span>
              <button class="btn btn-sm btn-primary" type="submit">${icon('refresh')} 重新匹配</button>
            </div>
          </form>
        </details>` : '';
      return `
        <div class="parsed-line ${esc(line.status)}">
          <div class="parsed-line-head">
            <strong><span class="line-no">${esc(line.line_no)}.</span>${esc(line.person)}</strong>
            <span class="line-status">${lineLabel}</span>
          </div>
          ${items.length ? `<div class="item-chips">${chips}</div>` : `<div class="line-raw">${esc(line.order_text || '未识别到订单内容')}</div>`}
          ${warningHtml}
          <div class="line-raw">原文：${esc(line.raw)}</div>
          ${editHtml}
        </div>`;
    }).join('')}`;
  }

  function openCellDetail(branchId, productIndex) {
    const product = S.products[productIndex];
    const branch = S.branches.find((item) => Number(item.id) === Number(branchId));
    if (!product || !branch) return;
    const entries = [];
    let total = 0;
    for (const chain of S.chains) {
      if (!chain.included || Number(chain.branch_id) !== Number(branchId)) continue;
      for (const line of chain.parsed?.lines || []) {
        for (const item of line.items || []) {
          if (Number(item.product_id) === Number(product.id)) {
            entries.push({ item, line, chain });
            total += Number(item.qty) || 0;
          }
        }
      }
    }
    const body = entries.length ? `
      <div class="source-list">
        ${entries.map(({ item, line, chain }) => `
          <div class="source-row">
            <div class="source-main">
              <strong>${esc(line.person)}</strong>
              <span class="source-meta">${esc(chain.label)} · ${esc(chain.branch_name)}</span>
              ${item.needs_review ? `<span class="source-note">${esc(item.note || '需要核对')}</span>` : ''}
            </div>
            <div class="source-qty">${fmtQty(item.qty)} <small>${esc(item.unit)}</small></div>
          </div>`).join('')}
      </div>` : `<div class="empty-state" style="padding:24px 16px"><h3>暂无明细</h3><p>该支局和商品下没有计入汇总的订单。</p></div>`;

    openModal({
      title: `${branch.name} · ${product.name}`,
      subtitle: `${product.order_unit} · 点击来源可查看具体订单`,
      body: `<div class="detail-block"><div class="modal-badges">${pill('ok', `合计 ${fmtQty(total)} ${product.order_unit}`)}</div></div>${body}`,
      footer: `<button class="btn" type="button" data-action="close-modal">关闭</button>`,
    });
  }

  function openChainDetail(chainId) {
    const chain = S.chains.find((item) => Number(item.id) === Number(chainId));
    if (!chain) return;
    const status = chainStatus(chain);
    const badges = [pill(status.type, status.label)];
    if (chain.entry_type === 'supplement') badges.push(pill('info', '补充订单'));
    if (chain.duplicate_alert) badges.push(pill('error', '与其他接龙内容相同'));
    if (!chain.included) badges.push(pill('muted', '当前未计入汇总'));
    const issueLines = chain.parsed?.issues || [];
    const topIssueHtml = issueLines.length && !(chain.parsed?.lines || []).length
      ? `<div class="issue-list">${issueLines.map((issue) => `<div class="issue-line">${icon('alert')}<span>${esc(issue.message)}</span></div>`).join('')}</div>`
      : '';
    const duplicateHtml = chain.duplicate_alert
      ? `<div class="callout callout-danger" style="margin-bottom:14px"><div class="callout-icon">${icon('alert')}</div><div class="callout-body"><div class="callout-title">内容与其他接龙相同</div><div class="callout-text">同一活动下出现了内容完全相同的接龙，可能是重复转发或重复提交。请确认是否应只保留一条。</div></div></div>`
      : '';
    const reviewButton = (chain.pending || chain.review_status === 'reviewed')
      ? `<button class="btn btn-sm" type="button" data-action="chain-review" data-chain-id="${chain.id}" data-reviewed="${chain.review_status === 'reviewed' ? '0' : '1'}">
          ${chain.review_status === 'reviewed' ? icon('refresh') + ' 恢复待核对' : icon('check') + ' 标记已核对'}
        </button>`
      : '';
    const includeButton = `<button class="btn btn-sm ${chain.included ? 'btn-danger-ghost' : ''}" type="button" data-action="chain-include" data-chain-id="${chain.id}" data-included="${chain.included ? '0' : '1'}">
        ${chain.included ? icon('x') + ' 从汇总移除' : icon('check') + ' 恢复计入'}
      </button>`;
    const body = `
      <div class="modal-badges">${badges.join('')}</div>
      ${duplicateHtml}
      ${topIssueHtml}
      <div class="detail-block">
        <div class="detail-label">解析结果</div>
        <div class="parsed-lines">${parsedLinesHtml(chain)}</div>
      </div>
      <details class="chain-detail-raw">
        <summary>查看原始接龙文本</summary>
        <pre class="raw-box">${esc(chain.raw_text)}</pre>
      </details>
      <details class="fold">
        <summary>编辑接龙原文（管理员）</summary>
        <div class="fold-body">
          <form class="edit-form" data-form="admin-edit-chain" data-chain-id="${chain.id}">
            <div class="field">
              <label>群名称 / 接龙名称</label>
              <input class="input" name="label" value="${esc(chain.label)}" maxlength="80" autocomplete="off">
            </div>
            <div class="field">
              <label>完整接龙原文</label>
              <textarea class="textarea code-like" name="raw_text">${esc(chain.raw_text)}</textarea>
            </div>
            <div><button class="btn btn-sm btn-primary" type="submit">${icon('check')} 保存并重新解析</button></div>
          </form>
        </div>
      </details>`;

    openModal({
      title: chainTitle(chain),
      subtitle: `第 ${chain.version} 版 · 最近更新 ${fmtDateTime(chain.updated_at, true)} · ${chain.people_count} 人 / ${chain.item_count} 项`,
      body,
      footer: `
        ${includeButton}
        ${reviewButton}
        <button class="btn btn-sm btn-danger-ghost" type="button" data-action="delete-chain" data-chain-id="${chain.id}">${icon('trash')} 删除接龙</button>
        <button class="btn btn-sm" type="button" data-action="close-modal">关闭</button>
      `,
      wide: true,
    });
  }

  function openRenameBranch(branchId) {
    const branch = S.branches.find((item) => Number(item.id) === Number(branchId));
    if (!branch) return;
    openModal({
      title: '重命名支局',
      subtitle: '修改名称后，已发出的旧填报链接和旧二维码会失效，系统会给这个支局生成新的链接和二维码。',
      body: `
        <div class="callout callout-warn" style="margin-bottom:12px">
          <div class="callout-icon">${icon('alert')}</div>
          <div class="callout-body">
            <div class="callout-title">名称改变会重新生成二维码</div>
            <div class="callout-text">如果只是修正名称，请确认后保存；保存后需要把新的填报链接或二维码重新发给负责人。</div>
          </div>
        </div>
        <form id="rename-branch-form" data-form="rename-branch" data-branch-id="${branch.id}">
          <div class="field">
            <label for="rename-branch-input">支局名称</label>
            <input id="rename-branch-input" class="input" name="name" value="${esc(branch.name)}" maxlength="80" required autofocus autocomplete="off">
          </div>
        </form>`,
      footer: `
        <button class="btn" type="button" data-action="close-modal">取消</button>
        <button class="btn btn-primary" type="submit" form="rename-branch-form">${icon('check')} 保存名称</button>`,
    });
  }

  function openBranchQr(branchId) {
    const branch = S.branches.find((item) => Number(item.id) === Number(branchId));
    if (!branch) return;
    const qrSrc = `/api/admin/branches/${branch.id}/qr.png?v=${encodeURIComponent(branch.token)}`;
    openModal({
      title: `${branch.name} · 二维码`,
      subtitle: '二维码由该支局的固定填报链接生成；反复生成时保持不变。修改支局名称后会生成新的二维码。',
      body: `
        <div class="branch-qr-panel">
          <img class="branch-qr-image" src="${esc(qrSrc)}" alt="${esc(branch.name)} 二维码" width="320" height="320">
          <div class="branch-qr-info">
            <div class="branch-qr-name">${esc(branch.name)}</div>
            <code class="branch-qr-link">${esc(branchUrl(branch.token))}</code>
            <div class="branch-qr-hint">微信扫一扫或手机相机扫描即可打开本支局填报页。二维码内容只包含该支局的固定填报链接。</div>
          </div>
        </div>`,
      footer: `
        <a class="btn" href="${esc(qrSrc)}&download=1" download>${icon('download')} 下载二维码</a>
        <button class="btn" type="button" data-action="copy-link" data-token="${esc(branch.token)}">${icon('copy')} 复制链接</button>
        <button class="btn" type="button" data-action="close-modal">关闭</button>`,
    });
  }

  function openSupplementModal(branchId) {
    const branch = S.branches.find((item) => Number(item.id) === Number(branchId));
    if (!branch) return;
    const isOpen = S.campaign.status === 'open';
    const hasProducts = (S.products || []).length > 0;
    const canAdd = isOpen && hasProducts;
    const notices = [];
    if (!isOpen) notices.push('本期收集已结束，请先回到工作台重新开放收集。');
    if (!hasProducts) notices.push('当前活动还没有商品，请先到“商品设置”添加本期商品。');
    openModal({
      title: `补充订单 · ${branch.name}`,
      subtitle: '管理员单独追加新增订单，不会修改已有接龙；保存后该支局会恢复为未交齐。',
      body: `
        <form id="supplement-form" data-form="admin-supplement" data-branch-id="${branch.id}">
          <div class="field" style="margin-bottom:12px">
            <label for="supplement-label">补充名称</label>
            <input id="supplement-label" class="input" name="label" maxlength="80"
              placeholder="可留空，系统自动命名为“补充1”" autocomplete="off">
          </div>
          <div class="field">
            <label for="supplement-raw">补充订单内容</label>
            <textarea id="supplement-raw" class="textarea code-like" name="raw_text"
              placeholder="只填本次新增的订单，例如：&#10;1. 张三 虾仁2份&#10;2. 李四 原味瓜子1份" required></textarea>
            <div class="hint">补充模式第1条也会计入统计。不要粘贴已经提交过的完整接龙，否则会重复统计。</div>
          </div>
          ${notices.map((text) => `
            <div class="callout callout-warn" style="margin-top:12px;margin-bottom:0">
              <div class="callout-icon">${icon('alert')}</div>
              <div class="callout-body"><div class="callout-text">${esc(text)}</div></div>
            </div>`).join('')}
        </form>`,
      footer: `
        <button class="btn" type="button" data-action="close-modal">取消</button>
        <button class="btn btn-primary" type="submit" form="supplement-form" ${canAdd ? '' : 'disabled'}>
          ${icon('check')} AI识别并保存补充订单
        </button>`,
    });
  }

  function openCampaignModal() {
    const campaign = S.campaign;
    openModal({
      title: '编辑活动',
      subtitle: '活动名称、截止时间会显示在支局填报页顶部。',
      body: `
        <form id="edit-campaign-form" data-form="edit-campaign">
          <div class="field" style="margin-bottom:12px">
            <label for="edit-campaign-name">活动名称</label>
            <input id="edit-campaign-name" class="input" name="name" value="${esc(campaign.name)}" maxlength="80" required autofocus autocomplete="off">
          </div>
          <div class="field">
            <label for="edit-campaign-deadline">截止时间（文字说明）</label>
            <input id="edit-campaign-deadline" class="input" name="deadline" value="${esc(campaign.deadline || '')}" maxlength="120" placeholder="例如：本周日 12:00" autocomplete="off">
            <div class="hint">第一版不按真实时间锁定，由管理员手动“结束收集”。</div>
          </div>
        </form>`,
      footer: `
        <button class="btn" type="button" data-action="close-modal">取消</button>
        <button class="btn btn-primary" type="submit" form="edit-campaign-form">${icon('check')} 保存活动</button>`,
    });
  }

  function openNewCampaignModal() {
    openModal({
      title: '新建下一期活动',
      subtitle: '新活动会成为当前活动，支局名单和支局链接保持不变，但商品设置会重置为空。',
      body: `
        <form id="new-campaign-form" data-form="new-campaign">
          <div class="field" style="margin-bottom:12px">
            <label for="new-campaign-name">活动名称</label>
            <input id="new-campaign-name" class="input" name="name" maxlength="80" placeholder="例如：示例团购第十三期优惠购" required autofocus autocomplete="off">
          </div>
          <div class="field" style="margin-bottom:12px">
            <label for="new-campaign-deadline">截止时间（文字说明）</label>
            <input id="new-campaign-deadline" class="input" name="deadline" maxlength="120" placeholder="例如：下周日 12:00" autocomplete="off">
          </div>
          <div class="note-strip" style="margin-top:10px;margin-bottom:0">
            ${icon('info')}
            <span>新一期不会复制旧商品，商品设置会重置为空。创建后请到“商品设置”重新添加本期商品；上一期商品仍保留在旧活动中。</span>
          </div>
        </form>`,
      footer: `
        <button class="btn" type="button" data-action="close-modal">取消</button>
        <button class="btn btn-primary" type="submit" form="new-campaign-form">${icon('plus')} 创建活动</button>`,
    });
  }

  // ---------------------------------------------------------------------
  // 操作
  // ---------------------------------------------------------------------
  async function setCampaign(campaignId) {
    try {
      await api(`/api/admin/campaigns/${campaignId}/activate`, { method: 'POST' });
      await loadState();
      toast('已切换活动');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      toast(err.message || '切换活动失败', 'error');
      await loadState();
    }
  }

  async function toggleCampaignStatus() {
    const campaign = S.campaign;
    const nextStatus = campaign.status === 'open' ? 'closed' : 'open';
    if (nextStatus === 'closed') {
      const confirmed = window.confirm('结束后，支局将无法继续提交、更新或删除接龙。确定要结束本期收集吗？');
      if (!confirmed) return;
    }
    await api(`/api/admin/campaigns/${campaign.id}`, { method: 'PATCH', body: { status: nextStatus } });
    await loadState();
    toast(nextStatus === 'closed' ? '已结束本期收集' : '已重新开放收集');
  }

  async function actionChainReview(chainId, reviewed) {
    await api(`/api/admin/chains/${chainId}`, { method: 'PATCH', body: { review_status: reviewed ? 'reviewed' : 'auto' } });
    closeModal();
    await loadState();
    toast(reviewed ? '已标记为已核对' : '已恢复为待核对');
  }

  async function actionChainInclude(chainId, included) {
    await api(`/api/admin/chains/${chainId}`, { method: 'PATCH', body: { included: included ? 1 : 0 } });
    closeModal();
    await loadState();
    toast(included ? '已恢复到汇总' : '已从汇总移除');
  }

  async function actionDeleteChain(chainId) {
    const chain = S.chains.find((item) => Number(item.id) === Number(chainId));
    const label = chain ? `${chain.branch_name} · ${chain.label}` : '这条接龙';
    if (!window.confirm(`确定删除“${label}”吗？删除后无法恢复。`)) return;
    await api(`/api/admin/chains/${chainId}`, { method: 'DELETE' });
    closeModal();
    await loadState();
    toast('接龙已删除');
  }

  async function actionDeleteBranch(branchId) {
    const branch = S.branches.find((item) => Number(item.id) === Number(branchId));
    if (!branch) return;
    if (branch.all_chain_count > 0) {
      toast('请先删除该支局下的接龙记录', 'warn');
      return;
    }
    if (!window.confirm(`确定删除支局“${branch.name}”吗？它的填报链接会立即失效。`)) return;
    await api(`/api/admin/branches/${branchId}`, { method: 'DELETE' });
    await loadState();
    toast('支局已删除');
  }

  async function actionRemoveProduct(button) {
    const row = button.closest('[data-product-row]');
    if (!row) return;
    const productId = row.dataset.productId;
    if (!productId) {
      row.remove();
      renumberProductRows();
      return;
    }
    if (!window.confirm('确定删除这个商品吗？已经被接龙使用的商品不能删除。')) return;
    await api(`/api/admin/products/${productId}`, { method: 'DELETE' });
    await loadState();
    toast('商品已删除');
  }

  async function actionReparse() {
    const confirmed = window.confirm('将调用 DeepSeek AI 重新识别当前活动的全部接龙，会消耗 API 额度，并把已核对状态重置。继续吗？');
    if (!confirmed) return;
    const payload = await api('/api/admin/reparse', { method: 'POST' });
    await loadState();
    const failed = Number(payload.failed || 0);
    toast(
      failed
        ? `已重新解析 ${payload.count} 条接龙，其中 ${failed} 条 AI 识别失败，请查看接龙记录`
        : `已用 DeepSeek 重新解析 ${payload.count} 条接龙`,
      failed ? 'warn' : 'success'
    );
  }

  async function submitForm(form) {
    const kind = form.dataset.form;
    const btn = form.querySelector('button[type="submit"]') || document.querySelector(`button[form="${form.id}"]`);
    if (btn) {
      if (btn.classList.contains('is-busy')) return;
      btn.classList.add('is-busy');
      btn.disabled = true;
    }
    try {
      if (kind === 'add-branch') {
        const name = form.querySelector('[name="name"]').value.trim();
        if (!name) throw new Error('请输入支局名称');
        await api('/api/admin/branches', { method: 'POST', body: { name } });
        await loadState();
        toast('支局已添加');
      } else if (kind === 'rename-branch') {
        const name = form.querySelector('[name="name"]').value.trim();
        if (!name) throw new Error('请输入支局名称');
        const payload = await api(`/api/admin/branches/${form.dataset.branchId}`, { method: 'PATCH', body: { name } });
        closeModal();
        await loadState();
        toast(payload?.branch?.token_changed ? '支局名称已更新；填报链接和二维码已重新生成' : '支局名称已更新');
      } else if (kind === 'edit-campaign') {
        const name = form.querySelector('[name="name"]').value.trim();
        const deadline = form.querySelector('[name="deadline"]').value.trim();
        if (!name) throw new Error('请输入活动名称');
        await api(`/api/admin/campaigns/${S.campaign.id}`, { method: 'PATCH', body: { name, deadline } });
        closeModal();
        await loadState();
        toast('活动信息已保存');
      } else if (kind === 'new-campaign') {
        const name = form.querySelector('[name="name"]').value.trim();
        const deadline = form.querySelector('[name="deadline"]').value.trim();
        if (!name) throw new Error('请输入活动名称');
        await api('/api/admin/campaigns', { method: 'POST', body: { name, deadline } });
        closeModal();
        if (window.location.hash !== '#products') {
          history.replaceState(null, '', '#products');
        }
        await loadState();
        window.scrollTo({ top: 0, behavior: 'smooth' });
        toast('新一期已创建并切换，商品设置已重置，请添加本期商品');
      } else if (kind === 'admin-supplement') {
        const branchId = Number(form.dataset.branchId);
        const label = form.querySelector('[name="label"]').value.trim();
        const rawText = form.querySelector('[name="raw_text"]').value;
        if (!rawText.trim()) throw new Error('请填写补充订单内容');
        const body = { branch_id: branchId, label, raw_text: rawText };
        let payload;
        try {
          payload = await api('/api/admin/chains/supplement', { method: 'POST', body });
        } catch (err) {
          if (err.data && err.data.code === 'duplicate_content') {
            const existing = err.data.existing_label || '已有接龙';
            const confirmed = window.confirm(
              `检测到与“${existing}”内容完全相同，可能是重复添加。\n\n点击“确定”仍保存；点击“取消”返回检查。`
            );
            if (!confirmed) return;
            payload = await api('/api/admin/chains/supplement', { method: 'POST', body: { ...body, force: true } });
          } else {
            throw err;
          }
        }
        closeModal();
        await loadState();
        toast(
          payload?.message || '补充订单已添加，支局已恢复为未交齐',
          payload?.chain?.parse_status === 'error' ? 'warn' : 'success'
        );
      } else if (kind === 'admin-edit-chain') {
        const chainId = form.dataset.chainId;
        const label = form.querySelector('[name="label"]').value.trim();
        const rawText = form.querySelector('[name="raw_text"]').value;
        if (!rawText.trim()) throw new Error('接龙内容不能为空');
        await api(`/api/admin/chains/${chainId}`, { method: 'PATCH', body: { label, raw_text: rawText } });
        closeModal();
        await loadState();
        toast('接龙已重新解析');
      } else if (kind === 'admin-edit-line') {
        const chainId = form.dataset.chainId;
        const lineIndex = Number(form.dataset.lineIndex);
        const raw = form.querySelector('[name="raw"]').value.trim();
        if (!raw) throw new Error('订单原文不能为空');
        if (/[\r\n]/.test(raw)) throw new Error('一次只能修改一条订单原文');
        const payload = await api(
          `/api/admin/chains/${chainId}/lines/${lineIndex}`,
          { method: 'PATCH', body: { raw } }
        );
        closeModal();
        await loadState();
        openChainDetail(chainId);
        toast(payload?.message || '该条订单已重新匹配');
      } else if (kind === 'save-products') {
        const products = [...form.querySelectorAll('[data-product-row]')].map((row) => ({
          id: row.dataset.productId ? Number(row.dataset.productId) : undefined,
          name: row.querySelector('[name="name"]').value.trim(),
          order_unit: row.querySelector('[name="order_unit"]').value.trim() || '份',
          price: row.querySelector('[name="price"]').value.trim(),
          spec: row.querySelector('[name="spec"]').value.trim(),
          aliases: row.querySelector('[name="aliases"]').value,
        })).filter((product) => product.name);
        if (!products.length) throw new Error('请至少填写一个商品名称');
        await api('/api/admin/products/bulk', { method: 'POST', body: { products } });
        await loadState();
        toast('商品设置已保存；修改商品后请重新解析接龙');
      }
    } catch (err) {
      toast(err.message || '操作失败', 'error');
    } finally {
      if (btn) {
        btn.classList.remove('is-busy');
        btn.disabled = false;
      }
    }
  }

  async function saveBranchOrder(order) {
    try {
      await api('/api/admin/branches/reorder', { method: 'POST', body: { branch_ids: order } });
      await loadState();
      toast('支局顺序已保存');
    } catch (err) {
      toast(err.message || '保存支局顺序失败', 'error');
      await loadState();
    }
  }

  function positionBranchPlaceholder(clientY) {
    if (!branchDrag) return;
    const { list, placeholder, row } = branchDrag;
    const siblings = [...list.querySelectorAll('[data-branch-row]')];
    let inserted = false;
    for (const sibling of siblings) {
      if (sibling === row) continue;
      const rect = sibling.getBoundingClientRect();
      if (clientY < rect.top + rect.height / 2) {
        list.insertBefore(placeholder, sibling);
        inserted = true;
        break;
      }
    }
    if (!inserted) list.appendChild(placeholder);
  }

  function onBranchDragMove(event) {
    if (!branchDrag || event.pointerId !== branchDrag.pointerId) return;
    if (event.cancelable) event.preventDefault();
    branchDrag.lastY = event.clientY;
    branchDrag.row.style.top = `${event.clientY - branchDrag.offsetY}px`;
    positionBranchPlaceholder(event.clientY);
  }

  function branchDragAutoScroll() {
    if (!branchDrag) return;
    const y = branchDrag.lastY;
    const edge = 86;
    let delta = 0;
    if (y < edge) delta = -Math.min(14, Math.ceil((edge - y) / 4));
    else if (y > window.innerHeight - edge) delta = Math.min(14, Math.ceil((y - (window.innerHeight - edge)) / 4));
    if (delta) {
      const before = window.scrollY;
      window.scrollBy(0, delta);
      if (window.scrollY !== before) positionBranchPlaceholder(y);
    }
    branchDrag.raf = requestAnimationFrame(branchDragAutoScroll);
  }

  function onBranchDragEnd(event) {
    if (!branchDrag || event.pointerId !== branchDrag.pointerId) return;
    finishBranchDrag();
  }

  function finishBranchDrag() {
    if (!branchDrag) return;
    const drag = branchDrag;
    branchDrag = null;
    window.cancelAnimationFrame(drag.raf);
    window.removeEventListener('pointermove', onBranchDragMove);
    window.removeEventListener('pointerup', onBranchDragEnd);
    window.removeEventListener('pointercancel', onBranchDragEnd);
    document.body.classList.remove('is-branch-dragging');
    if (drag.placeholder && drag.placeholder.parentNode === drag.list) {
      drag.list.insertBefore(drag.row, drag.placeholder);
    } else {
      drag.list.appendChild(drag.row);
    }
    drag.placeholder?.remove();
    drag.row.classList.remove('is-dragging');
    for (const property of ['position', 'top', 'left', 'width', 'height', 'margin', 'zIndex']) {
      drag.row.style[property] = '';
    }
    try { drag.handle.releasePointerCapture(drag.pointerId); } catch (error) { /* ignore */ }
    const newOrder = [...drag.list.querySelectorAll('[data-branch-row]')]
      .map((row) => Number(row.dataset.branchId));
    if (newOrder.join(',') !== drag.originalOrder.join(',')) {
      saveBranchOrder(newOrder);
    }
  }

  function startBranchDrag(row, handle, event) {
    if (branchDrag) return;
    const list = row.parentElement;
    if (!list || !list.classList.contains('manage-list')) return;
    event.preventDefault();
    const rect = row.getBoundingClientRect();
    const rows = [...list.querySelectorAll('[data-branch-row]')];
    const originalOrder = rows.map((item) => Number(item.dataset.branchId));
    const placeholder = document.createElement('div');
    placeholder.className = 'manage-row-placeholder';
    placeholder.style.height = `${rect.height}px`;
    list.insertBefore(placeholder, row.nextSibling);
    try { handle.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
    row.classList.add('is-dragging');
    row.style.position = 'fixed';
    row.style.top = `${rect.top}px`;
    row.style.left = `${rect.left}px`;
    row.style.width = `${rect.width}px`;
    row.style.height = `${rect.height}px`;
    row.style.margin = '0';
    row.style.zIndex = '1500';
    document.body.appendChild(row);
    document.body.classList.add('is-branch-dragging');
    branchDrag = {
      row, handle, placeholder, list, originalOrder,
      pointerId: event.pointerId, startY: event.clientY,
      lastY: event.clientY, offsetY: event.clientY - rect.top,
    };
    branchDrag.raf = requestAnimationFrame(branchDragAutoScroll);
    window.addEventListener('pointermove', onBranchDragMove, { passive: false });
    window.addEventListener('pointerup', onBranchDragEnd);
    window.addEventListener('pointercancel', onBranchDragEnd);
  }

  // ---------------------------------------------------------------------
  // 事件代理
  // ---------------------------------------------------------------------
  document.addEventListener('click', async (event) => {
    if (event.target instanceof Element && event.target.matches('[data-modal-backdrop]')) {
      closeModal();
      return;
    }
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl) return;
    const action = actionEl.dataset.action;

    if (action === 'close-modal') { closeModal(); return; }
    if (action === 'retry-load') { loadState(); return; }
    if (action === 'reload-state') { loadState().then(() => toast('数据已刷新', 'info')); return; }
    if (action === 'open-campaign-modal') { openCampaignModal(); return; }
    if (action === 'open-new-campaign') { openNewCampaignModal(); return; }
    if (action === 'toggle-campaign-status') {
      try { await toggleCampaignStatus(); } catch (err) { toast(err.message || '操作失败', 'error'); }
      return;
    }
    if (action === 'copy-link') {
      const ok = await copyText(branchUrl(actionEl.dataset.token));
      toast(ok ? '填报链接已复制' : '复制失败，请手动复制链接', ok ? 'success' : 'error');
      return;
    }
    if (action === 'copy-base-url') {
      const ok = await copyText(shareBaseUrl());
      toast(ok ? '支局访问地址已复制' : '复制失败，请手动复制地址', ok ? 'success' : 'error');
      return;
    }
    if (action === 'cell-detail') {
      openCellDetail(Number(actionEl.dataset.branchId), Number(actionEl.dataset.productIndex));
      return;
    }
    if (action === 'chain-detail') { openChainDetail(Number(actionEl.dataset.chainId)); return; }
    if (action === 'branch-qr') { openBranchQr(Number(actionEl.dataset.branchId)); return; }
    if (action === 'open-supplement') { openSupplementModal(Number(actionEl.dataset.branchId)); return; }
    if (action === 'rename-branch') { openRenameBranch(Number(actionEl.dataset.branchId)); return; }
    if (action === 'delete-branch') {
      try { await actionDeleteBranch(Number(actionEl.dataset.branchId)); } catch (err) { toast(err.message || '删除失败', 'error'); }
      return;
    }
    if (action === 'chain-review') {
      try { await actionChainReview(Number(actionEl.dataset.chainId), actionEl.dataset.reviewed === '1'); } catch (err) { toast(err.message || '操作失败', 'error'); }
      return;
    }
    if (action === 'chain-include') {
      try { await actionChainInclude(Number(actionEl.dataset.chainId), actionEl.dataset.included === '1'); } catch (err) { toast(err.message || '操作失败', 'error'); }
      return;
    }
    if (action === 'delete-chain') {
      try { await actionDeleteChain(Number(actionEl.dataset.chainId)); } catch (err) { toast(err.message || '删除失败', 'error'); }
      return;
    }
    if (action === 'add-product-row') {
      const container = document.getElementById('product-rows');
      if (!container) return;
      container.insertAdjacentHTML('beforeend', productRowHtml(null, container.querySelectorAll('[data-product-row]').length));
      renumberProductRows();
      const rows = container.querySelectorAll('[data-product-row]');
      const last = rows[rows.length - 1];
      if (last) {
        last.scrollIntoView({ behavior: 'smooth', block: 'center' });
        const nameInput = last.querySelector('[name="name"]');
        if (nameInput) nameInput.focus({ preventScroll: true });
      }
      return;
    }
    if (action === 'remove-product') {
      try { await actionRemoveProduct(actionEl); } catch (err) { toast(err.message || '删除失败', 'error'); }
      return;
    }
    if (action === 'reparse') {
      try { await actionReparse(); } catch (err) { toast(err.message || '操作失败', 'error'); }
      return;
    }
  });

  document.addEventListener('pointerdown', (event) => {
    const handle = event.target.closest ? event.target.closest('[data-drag-handle]') : null;
    if (!handle) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    if (event.isPrimary === false) return;
    const row = handle.closest('[data-branch-row]');
    if (row) startBranchDrag(row, handle, event);
  });

  document.addEventListener('submit', async (event) => {
    const form = event.target.closest('form[data-form]');
    if (!form) return;
    event.preventDefault();
    await submitForm(form);
  });

  document.addEventListener('input', (event) => {
    if (event.target.id === 'summary-search') applySummaryFilter(event.target.value);
    if (event.target.id === 'chain-search') applyChainFilter();
  });

  document.addEventListener('change', (event) => {
    if (event.target.id === 'chain-filter' || event.target.id === 'chain-kind-filter') applyChainFilter();
    if (event.target.id === 'side-campaign-select' || event.target.id === 'mobile-campaign-select') {
      const campaignId = Number(event.target.value);
      if (campaignId) setCampaign(campaignId);
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeModal();
  });

  window.addEventListener('hashchange', () => {
    if (!S) return;
    renderView();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  });

  // 初始化
  loadState();
})();
