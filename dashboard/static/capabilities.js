'use strict';
/* Capacidades por projeto: quais MCPs, skills, hooks e plugins cada projeto recebe.
   O PWA edita o rascunho e registra a aprovação; nada é aplicado daqui. Cada máquina pega a
   revisão aprovada no próximo `amh launch claude` dentro do projeto. Usa api/esc/$/handleError
   e loaders de app.js (carregado antes). */
(() => {
  const C = { ov: null, view: null, draft: null, name: null, target: null, sub: 'overview', q: '', filter: 'all',
    preview: null, timer: null, confirm: null, dirty: false };
  const ON = ['enabled', 'linked', 'always-on'];
  const KIND = { mcp: 'mcp', skills: 'skill', hooks: 'hook', plugins: 'plugin' };
  const SUBS = [['overview', 'Visão geral'], ['mcp', 'MCPs'], ['skills', 'Skills'], ['hooks', 'Hooks'],
    ['plugins', 'Plugins'], ['profiles', 'Perfis'], ['effective', 'Configuração efetiva']];
  const STATE = { enabled: ['ativa', 'ok'], linked: ['vem com o plugin', 'ok'], 'always-on': ['sempre ativa', 'muted'],
    disabled: ['desligada', ''], blocked: ['bloqueada', 'bad'], unavailable: ['indisponível', 'warn'], inherit: ['como hoje', 'muted'] };
  const LIMIT = 400;

  const root = () => $('#tab-caps');
  const decisions = () => (C.preview && C.preview.resolution && C.preview.resolution.decisions) || {};
  const sameCfg = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  async function loadCaps(force) {
    const r = root();
    if (!C.ov || force) r.innerHTML = '<div class="empty">Carregando…</div>';
    try {
      if (!C.ov || force) C.ov = await api('/api/caps');
      if (!C.ov.projects.length) {
        r.innerHTML = `<div class="card muted">Nenhum projeto publicado ainda. Dentro do projeto, na máquina:
          <span class="mono">amh capabilities publish</span> (publica o inventário daquela máquina/conta, sem segredos).</div>`;
        return;
      }
      if (!C.name || !C.ov.projects.some((p) => p.name === C.name)) C.name = C.ov.projects[0].name;
      if (!C.view || force) await openProject(C.name, C.target);
      else render();
    } catch (e) { handleError(e, r); }
  }

  async function openProject(name, target) {
    C.name = name; C.confirm = null;
    C.view = await api(`/api/caps/project?name=${encodeURIComponent(name)}&target=${encodeURIComponent(target || '')}`);
    C.target = C.view.target;
    C.draft = JSON.parse(JSON.stringify(C.view.doc.draft));
    C.dirty = false;
    await refreshPreview();
  }

  async function refreshPreview() {
    if (!C.target) { C.preview = null; render(); return; }
    try {
      C.preview = await api('/api/caps/project/preview', { method: 'POST',
        body: JSON.stringify({ name: C.name, target: C.target, draft: C.draft }) });
    } catch (e) { handleError(e, root()); return; }
    render();
  }

  function schedulePreview() {
    C.dirty = !sameCfg(C.draft, C.view.doc.draft);
    clearTimeout(C.timer);
    C.timer = setTimeout(refreshPreview, 250);
    render();
  }

  function setOverride(id, on) {
    C.draft.enable = C.draft.enable.filter((x) => x !== id);
    C.draft.disable = C.draft.disable.filter((x) => x !== id);
    if (on !== null) (on ? C.draft.enable : C.draft.disable).push(id);
    C.draft.enable.sort(); C.draft.disable.sort();
  }

  function locked(d) {
    if (!d) return 'sem decisão';
    if (d.state === 'always-on') return d.reasons[0];
    if (d.state === 'blocked') return d.reasons[0];
    if (d.state === 'enabled' && d.reasons[0] === 'obrigatório') return 'obrigatório';
    return '';
  }

  /* ---------------- render ---------------- */
  function render() {
    const v = C.view, r = root();
    if (!v) return;
    const proj = C.ov.projects.map((p) => `<option value="${esc(p.name)}" ${p.name === C.name ? 'selected' : ''}>
      ${esc(p.label)} · ${esc(p.account)}${p.pending ? ' •' : ''}</option>`).join('');
    const tgts = v.targets.map((t) => `<option ${t === C.target ? 'selected' : ''}>${esc(t)}</option>`).join('');
    const ap = v.doc.approved;
    const revs = (v.doc.revisions || []).slice().reverse()
      .map((x) => `<option value="${esc(x.revision)}">rev ${esc(x.revision)} · ${esc(fmtDate(x.approved_at))}</option>`).join('');
    const diff = (C.preview && C.preview.diff) || v.diff;
    const nDiff = Object.values(diff).reduce((n, d) => n + ((d.added || []).length + (d.removed || []).length || 1), 0);
    r.innerHTML = `
      <div class="card caps-head">
        <label>Projeto <select data-c="project">${proj}</select></label>
        <label>Máquina/conta <select data-c="target">${tgts || '<option>—</option>'}</select></label>
        <label>Modo <select data-c="mode">
          <option value="hybrid" ${C.draft.mode === 'hybrid' ? 'selected' : ''}>híbrido (mantém conectores claude.ai)</option>
          <option value="strict" ${C.draft.mode === 'strict' ? 'selected' : ''}>estrito (só os MCPs marcados)</option></select></label>
        <div class="caps-status">
          ${ap ? `<span class="pill ok">aprovada rev ${esc(ap.revision)}</span> <span class="muted">${esc(fmtDate(ap.approved_at))}</span>`
              : '<span class="pill warn">nunca aprovada — o agente inicia como hoje</span>'}
          ${nDiff ? `<span class="pill warn">${nDiff} mudança(s) pendente(s)</span>` : ''}
          ${C.dirty ? '<span class="pill">não salvo</span>' : ''}
        </div>
        <div class="actions">
          <button data-c="save" ${C.dirty ? '' : 'disabled'}>Salvar rascunho</button>
          <button class="approve" data-c="approve" ${nDiff || !ap ? '' : 'disabled'}>Aprovar…</button>
          ${revs ? `<select data-c="rev">${revs}</select><button class="ghost" data-c="rollback">Reverter…</button>` : ''}
        </div>
        ${confirmBox()}
      </div>
      <div class="subtabs caps-subs">${SUBS.map(([k, l]) => `<button data-c="sub" data-v="${k}" aria-selected="${C.sub === k}">${l}</button>`).join('')}</div>
      <div id="caps-body">${body()}</div>`;
  }

  function confirmBox() {
    if (!C.confirm) return '';
    const diff = C.preview ? C.preview.diff : C.view.diff;
    const lines = Object.entries(diff).map(([k, d]) => d.from ? `${k}: ${esc(d.from)} → ${esc(d.to)}`
      : `${k}: ${(d.added || []).map((x) => `+${esc(x)}`).concat((d.removed || []).map((x) => `−${esc(x)}`)).join(', ')}`);
    const what = C.confirm.kind === 'approve' ? 'Aprovar o rascunho' : `Reverter para a rev ${C.confirm.rev} (vira uma revisão nova)`;
    return `<div class="card caps-confirm"><strong>${what}?</strong>
      <div class="mono small">${lines.join('<br>') || 'sem diferenças de campo'}</div>
      <p class="muted">Vale para esta conta em todas as máquinas, no próximo <span class="mono">amh launch claude</span>.</p>
      <button class="approve" data-c="confirm">Confirmar</button> <button class="ghost" data-c="cancel">Cancelar</button></div>`;
  }

  function body() {
    if (!C.target) return '<div class="card muted">Nenhum inventário publicado para esta conta. Rode <span class="mono">amh capabilities publish</span> na máquina.</div>';
    if (!C.preview) return '<div class="empty">Calculando…</div>';
    if (C.sub === 'overview') return overview();
    if (C.sub === 'profiles') return profiles();
    if (C.sub === 'effective') return effective();
    return list(KIND[C.sub]);
  }

  /* Origem de cada número: medido (disco/sessão real), calculado (resolver), estimado, não verificado. */
  const PROV = { medido: 'ok', calculado: '', estimado: 'warn', 'não verificado': 'bad' };
  const tag = (k) => `<span class="pill ${PROV[k] || ''}">${esc(k)}</span>`;
  const n = (x) => (x === null || x === undefined ? '—' : esc(x));
  const cut = (a, b) => (b && a !== null && a !== undefined && a < b ? `−${Math.round((1 - a / b) * 100)}%` : '');

  function overview() {
    const s = C.preview.summary || {}, w = C.preview.resolution.warnings || [];
    const states = ['enabled', 'linked', 'always-on', 'disabled', 'blocked', 'unavailable'];
    const rows = Object.entries(s).map(([k, c]) => `<tr><td>${esc(k)}</td>${states.map((st) => `<td>${esc(c[st] || '')}</td>`).join('')}</tr>`).join('');
    const notes = (C.view.notes || []).map((x) => `<p class="muted small">${esc(x)}</p>`).join('');
    return `${layersCard()}${selectionCard()}
      <div class="card"><h3>Rascunho resolvido, por estado</h3>${notes}<table class="caps-table"><tr><th></th>${states.map((x) => `<th>${STATE[x][0]}</th>`).join('')}</tr>${rows}</table>
      ${w.map((x) => `<div class="pill warn">${esc(x)}</div>`).join(' ')}</div>
      ${observedCard()}${protectedCard()}${redundancyCard()}`;
  }

  function layersCard() {
    const L = C.preview.layers;
    if (!L) return '';
    const av = L.available, rs = L.resolved, o = C.view.observed, oc = (o && o.counts) || null;
    const obsTag = !o ? tag('não verificado') : o.current ? tag('medido') : `${tag('medido')} <span class="pill warn">rev antiga</span>`;
    const rows = [['MCPs', 'mcp', 'mcp_servers'], ['Skills registradas', 'skills', 'skills'],
      ['… que o modelo pode invocar', 'skills_model', null], ['Plugins', 'plugins', 'plugins'],
      ['Agentes de plugin', 'agents_plugin', 'agents'], ['Hooks', 'hooks', null], ['Ferramentas', null, 'tools']];
    const body = rows.map(([label, k, ok]) => `<tr><td>${label}</td><td>${k ? n(av[k]) : '—'}</td>
      <td>${k && rs ? n(rs[k]) : '—'}</td><td>${k && rs ? cut(rs[k], av[k]) : ''}</td>
      <td>${ok && oc ? n(oc[ok]) : '—'}</td></tr>`).join('');
    const est = `<tr class="caps-est"><td>Descrições de skills ≈ tokens</td><td>~${n(av.skill_desc_tokens_est)}</td>
      <td>${rs ? '~' + n(rs.skill_desc_tokens_est) : '—'}</td><td>${rs ? cut(rs.skill_desc_tokens_est, av.skill_desc_tokens_est) : ''}</td><td>—</td></tr>`;
    return `<div class="card"><h3>Camadas</h3>
      ${L.legacy_inventory ? '<p><span class="pill warn">inventário publicado antes da correção do catálogo: rode <span class="mono">amh capabilities publish</span> na máquina para contagens completas</span></p>' : ''}
      <table class="caps-table caps-layers"><tr><th></th><th>1 · Disponível ${tag('medido')}</th><th>3 · Resolvido ${tag('calculado')}</th>
        <th>redução</th><th>4 · Observado ${obsTag}</th></tr>${body}${est}</table>
      <p class="muted small">${tag('estimado')} ${esc(L.estimate_note)}</p>
      <p class="muted small">${esc(L.agents_note)} Observado conta todos os agentes e ferramentas da sessão, nativos inclusive: não compare linha a linha com o disponível.</p>
      ${rs ? '' : '<p class="muted">Rascunho sem seleção: o agente inicia como hoje (ambiente completo).</p>'}</div>`;
  }

  function selectionCard() {
    const sel = C.preview.layers && C.preview.layers.selection;
    if (!sel) return '';
    const profs = Object.entries(sel.profiles).map(([p, c]) => `<span class="pill ${c ? '' : 'warn'}">${esc(p)}: ${c === null ? 'desconhecido' : `${esc(c)} item(ns)`}</span>`).join(' ');
    const shared = Object.entries(sel.shared).map(([id, ps]) => `<div class="mono small">${esc(id)} <span class="muted">← ${ps.map(esc).join(', ')}</span></div>`).join('');
    const deps = sel.dependencies.map((d) => `<div class="mono small">${esc(d.id)} <span class="muted">${esc(d.reason)}</span></div>`).join('');
    return `<div class="card"><h3>2 · Seleção ${tag('calculado')}</h3>
      <p>${profs || '<span class="muted">nenhum perfil</span>'}</p>
      <p class="small">overrides do projeto: ${esc(sel.enable)} ligado(s), ${esc(sel.disable)} desligado(s) à mão · ${esc(sel.linked)} item(ns) vêm junto com plugins</p>
      ${shared ? `<details><summary>Compartilhados entre perfis (${Object.keys(sel.shared).length}) — decididos uma vez só</summary>${shared}</details>` : ''}
      ${deps ? `<details><summary>Dependências (${sel.dependencies.length}) — plugins ligados porque um componente pediu</summary>${deps}</details>` : ''}</div>`;
  }

  function observedCard() {
    const o = C.view.observed;
    return `<div class="card"><h3>4 · Observado numa sessão real</h3>${o ? `
        <p>${esc(fmtDate(o.at))} · Claude Code ${esc(o.claude_code_version || '?')} · rev ${esc(o.revision ?? '?')}</p>
        ${o.current ? '' : `<p><span class="pill warn">observado é da rev ${esc(o.revision ?? '?')}, a aprovada é a rev ${esc(o.approved_revision ?? '—')}: NÃO verificado</span></p>`}
        <p>${o.leaks ? `<span class="pill bad">${esc(o.leaks)} divergência(s)</span>` : (o.current ? '<span class="pill ok">MCPs, plugins e skills batem com o desejado</span>' : '')}
        MCP ${esc(o.counts?.mcp_servers ?? '?')} · skills ${esc(o.counts?.skills ?? '?')} · plugins ${esc(o.counts?.plugins ?? '?')}
        · agentes ${esc(o.counts?.agents ?? '?')} · ferramentas ${esc(o.counts?.tools ?? '?')}
        ${o.usage && !o.usage.invalid ? ` · pico de ${esc(o.usage.descendants)} processos filhos, ${esc(o.usage.descendants_rss_mib)} MiB (RSS somado)` : ''}
        ${o.usage && o.usage.invalid ? ` · <span class="pill warn">benchmark inválido: ${esc(o.usage.invalid)}</span>` : ''}</p>
        ${(o.problems || []).length ? `<div class="mono small">${o.problems.slice(0, 20).map(esc).join('<br>')}</div>` : ''}
        <p class="muted small">Hooks: contados por evento, sem saber qual comando rodou — não entram no "bate com o desejado".</p>`
      : `<p>${tag('não verificado')} Na máquina: <span class="mono">amh project verify --bench</span> (sobe uma sessão de teste e compara; usa uma chamada ao modelo).</p>`}
      <p class="muted">Selecionado aqui = desejado. Só o <em>observado</em> prova que está ativo.</p></div>`;
  }

  function protectedCard() {
    const ps = (C.preview.layers && C.preview.layers.protected) || [];
    if (!ps.length) return '';
    return `<div class="card"><h3>Capacidades protegidas</h3><p class="muted small">Seguem a config global; nenhum perfil ou override de projeto as desliga.</p>
      ${ps.map((p) => `<div class="small"><span class="mono">${esc(p.id)}</span> ${p.state ? `<span class="pill ${(STATE[p.state] || [])[1] || ''}">${esc((STATE[p.state] || [p.state])[0])}</span>` : ''}</div>`).join('')}</div>`;
  }

  function redundancyCard() {
    const R = C.preview.redundancy || C.view.redundancy;
    if (!R) return '';
    const LV = [['proven', 'Duplicação comprovada', 'bad'], ['possible', 'Sobreposição possível', 'warn'], ['collision', 'Colisão de nome', '']];
    const group = ([lv, label]) => {
      const fs = R.findings.filter((f) => f.level === lv);
      if (!fs.length) return '';
      return `<details><summary>${label} (${fs.length})</summary>${fs.map((f) => `<div class="caps-red"><div class="small">${esc(f.why)}</div>
        ${f.members.map((m) => `<div class="mono small">${esc(m.id)} <span class="muted">${esc(m.source || '')}${m.plugin ? ' · ' + esc(m.plugin) : ''}${m.version ? ' · v' + esc(m.version) : ''}${m.account ? ' · ' + esc(m.account) : ''}</span>
          ${m.state ? `<span class="pill ${(STATE[m.state] || [])[1] || ''}">${esc((STATE[m.state] || [m.state])[0])}</span>` : ''}</div>`).join('')}</div>`).join('')}</details>`;
    };
    return `<div class="card"><h3>Redundâncias <span class="muted small">só leitura: nada é removido ou desligado daqui</span></h3>
      <p>${LV.map(([lv, label, cls]) => `<span class="pill ${cls}">${label}: ${esc(R.summary[lv])}</span>`).join(' ')}</p>
      ${LV.map(group).join('')}</div>`;
  }

  function list(kind) {
    const dec = decisions(), q = C.q.toLowerCase();
    const all = C.view.inventory.filter((i) => i.kind === kind);
    const rows = all.filter((i) => {
      const d = dec[i.id] || {};
      if (C.filter === 'on' && !ON.includes(d.state)) return false;
      if (C.filter === 'off' && ON.includes(d.state)) return false;
      if (C.filter === 'manual' && !C.draft.enable.includes(i.id) && !C.draft.disable.includes(i.id)) return false;
      if (C.filter === 'problem' && !['blocked', 'unavailable'].includes(d.state)) return false;
      return !q || `${i.id} ${i.description || ''}`.toLowerCase().includes(q);
    });
    const shown = rows.slice(0, LIMIT);
    const head = `<div class="caps-tools">
      <input type="search" data-c="q" placeholder="buscar nome, origem, descrição" value="${esc(C.q)}">
      <select data-c="filter">${[['all', 'todas'], ['on', 'ativas'], ['off', 'desligadas'], ['manual', 'override manual'], ['problem', 'bloqueadas/indisponíveis']]
        .map(([k, l]) => `<option value="${k}" ${C.filter === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
      <button class="ghost" data-c="bulk" data-v="on">Ligar as visíveis</button>
      <button class="ghost" data-c="bulk" data-v="off">Desligar as visíveis</button>
      <span class="muted">${rows.length} de ${all.length}${rows.length > LIMIT ? ` (mostrando ${LIMIT}: refine a busca)` : ''}</span></div>`;
    const note = kind === 'hook' ? '<p class="muted">Hooks globais rodam em todo projeto (o Claude Code não desliga hook individual). Opcionais vêm de ~/.config/amh/capabilities/hooks.json de cada máquina.</p>'
      : kind === 'skill' ? '<p class="muted">Skill de plugin não desliga sozinha: desligue o plugin. Skills do usuário e do repo desligam individualmente.</p>' : '';
    return `<div class="card">${head}${note}<div class="caps-list">${shown.map((i) => row(i, dec[i.id])).join('')}</div></div>`;
  }

  function row(i, d) {
    d = d || { state: 'disabled', reasons: [] };
    const lock = locked(d), on = ON.includes(d.state);
    const manual = C.draft.enable.includes(i.id) ? 'ligada à mão' : C.draft.disable.includes(i.id) ? 'desligada à mão' : '';
    const [label, cls] = STATE[d.state] || [d.state, ''];
    return `<div class="caps-row">
      <input type="checkbox" data-c="toggle" data-id="${esc(i.id)}" ${on ? 'checked' : ''} ${lock || d.state === 'linked' ? 'disabled' : ''}
        title="${esc(lock || (d.state === 'linked' ? 'vem com o plugin' : ''))}">
      <div class="caps-main"><div><strong>${esc(i.name)}</strong> <span class="pill ${cls}">${esc(label)}</span>
        ${i.model_invocable === false ? '<span class="pill muted" title="disable-model-invocation: a descrição não vai para o contexto do modelo">só comando /</span>' : ''}
        <span class="muted mono small">${esc(i.source)}${i.plugin ? ' · ' + esc(i.plugin) : ''}${i.version ? ' · v' + esc(i.version) : ''}</span>
        ${manual ? `<span class="pill">${manual}</span> <button class="ghost small" data-c="unset" data-id="${esc(i.id)}">usar o do perfil</button>` : ''}</div>
        <div class="muted small">${esc(i.description || '')}</div>
        <div class="small">${(d.reasons || []).map(esc).join(' · ')}</div>
        ${(i.missing || []).length ? `<div class="small warn">falta: ${i.missing.map(esc).join(', ')}</div>` : ''}
        ${i.components ? `<div class="small muted">traz: ${esc((i.components.skills || []).length)} skills${skillsBy(i.components)}, ${esc((i.components.mcp || []).length)} MCP${i.components.hooks ? ', hooks' : ''}${i.components.agents ? `, ${esc(i.components.agents)} agents` : ''}${i.components.commands ? `, ${esc(i.components.commands)} comandos` : ''} — desligar o plugin desliga tudo isso${i.components.skill_md_unregistered ? ` · ${esc(i.components.skill_md_unregistered)} SKILL.md no disco que o plugin não registra` : ''}</div>` : ''}
      </div></div>`;
  }

  function skillsBy(c) {
    const by = Object.entries(c.skills_by || {});
    return by.length ? ` (${by.map(([k, v]) => `${esc(v)} por ${esc(k)}`).join(', ')})` : '';
  }

  function profiles() {
    const ps = Object.entries(C.ov.profiles).sort(([a], [b]) => a.localeCompare(b));
    return `<div class="card"><h3>Perfis deste projeto</h3><p class="muted">Composáveis: a ordem não importa; overrides manuais vencem os perfis.</p>
      ${ps.map(([n, p]) => `<label class="caps-row"><input type="checkbox" data-c="profile" data-v="${esc(n)}" ${C.draft.profiles.includes(n) ? 'checked' : ''}>
        <div class="caps-main"><strong>${esc(n)}</strong> <span class="muted small">${p.builtin ? 'embutido' : 'seu'}</span>
        <div class="muted small">${esc(p.description || '')}</div><div class="mono small">${(p.include || []).map(esc).join('  ')}</div></div></label>`).join('')}</div>
      <div class="card"><h3>Novo perfil</h3>
        <input data-c="pname" placeholder="nome (ex.: ios-trabalho)"> <input data-c="pdesc" placeholder="descrição">
        <textarea data-c="pinc" rows="4" placeholder="um padrão por linha, ex.:\nmcp:*:xcodebuild*\nskill:*:swift*\nplugin:ios-swift-skills@*"></textarea>
        <button data-c="pcreate">Criar perfil</button></div>`;
  }

  function effective() {
    const e = C.preview.resolution.effective, s = C.preview.settings;
    if (!e) return '<div class="card muted">Rascunho sem seleção: o agente inicia como hoje.</div>';
    const lst = (t, xs) => `<p><strong>${t}</strong> (${xs.length}): <span class="mono small">${xs.map(esc).join(', ') || '—'}</span></p>`;
    return `<div class="card"><h3>O que o agente recebe (rascunho)</h3>
      ${lst('MCP ativos', e.mcp)}${lst('Skills ativas', e.skills)}${lst('Skills desligadas (skillOverrides)', e.skills_off)}
      ${lst('Plugins ligados', Object.keys(e.plugins).filter((k) => e.plugins[k]))}${lst('Hooks opcionais', e.hooks)}
      ${lst('MCP negados por nome', e.mcp_denied)}</div>
      <div class="card"><h3>--settings gerado (modo ${esc(C.draft.mode)})</h3>
      <p class="muted">Sem credenciais. No modo estrito, a máquina gera também o mcp.json localmente.</p>
      <pre class="mono small caps-pre">${esc(JSON.stringify(s, null, 2))}</pre></div>`;
  }

  /* ---------------- eventos ---------------- */
  async function save() {
    const res = await api('/api/caps/project/draft', { method: 'POST',
      body: JSON.stringify({ name: C.name, base_hash: C.view.item_hash, draft: C.draft }) });
    C.view.item_hash = res.item_hash; C.view.doc.draft = JSON.parse(JSON.stringify(C.draft)); C.dirty = false;
  }

  async function onClick(ev) {
    const el = ev.target.closest('[data-c]');
    if (!el || el.tagName === 'SELECT' || el.tagName === 'INPUT' && el.type !== 'checkbox' && el.type !== 'button') return;
    const c = el.dataset.c;
    try {
      if (c === 'sub') { C.sub = el.dataset.v; render(); }
      else if (c === 'toggle') { setOverride(el.dataset.id, el.checked); schedulePreview(); }
      else if (c === 'unset') { setOverride(el.dataset.id, null); schedulePreview(); }
      else if (c === 'profile') {
        C.draft.profiles = el.checked ? [...new Set([...C.draft.profiles, el.dataset.v])].sort() : C.draft.profiles.filter((p) => p !== el.dataset.v);
        schedulePreview();
      } else if (c === 'bulk') {
        const dec = decisions(), q = C.q.toLowerCase();
        C.view.inventory.filter((i) => i.kind === KIND[C.sub] && (!q || `${i.id} ${i.description || ''}`.toLowerCase().includes(q)))
          .slice(0, LIMIT).forEach((i) => { const d = dec[i.id]; if (!locked(d) && d.state !== 'linked') setOverride(i.id, el.dataset.v === 'on'); });
        schedulePreview();
      } else if (c === 'save') { await save(); C.ov = await api('/api/caps'); await refreshPreview(); }
      else if (c === 'approve') { C.confirm = { kind: 'approve' }; render(); }
      else if (c === 'rollback') { C.confirm = { kind: 'rollback', rev: Number(root().querySelector('[data-c="rev"]').value) }; render(); }
      else if (c === 'cancel') { C.confirm = null; render(); }
      else if (c === 'confirm') {
        if (C.dirty) await save();
        const k = C.confirm.kind, path = k === 'approve' ? 'approve' : 'rollback';
        const payload = { name: C.name, base_hash: C.view.item_hash, ...(k === 'rollback' ? { revision: C.confirm.rev } : {}) };
        await api(`/api/caps/project/${path}`, { method: 'POST', body: JSON.stringify(payload) });
        C.ov = await api('/api/caps'); await openProject(C.name, C.target);
      } else if (c === 'pcreate') {
        const val = (s) => root().querySelector(`[data-c="${s}"]`).value.trim();
        await api('/api/caps/profile', { method: 'POST', body: JSON.stringify({ name: val('pname'), description: val('pdesc'),
          include: val('pinc').split('\n').map((x) => x.trim()).filter(Boolean) }) });
        C.ov = await api('/api/caps'); render();
      }
    } catch (e) {
      const box = document.createElement('div'); box.className = 'card error';
      box.textContent = `Erro: ${e.message}${String(e.message).startsWith('409') ? ' — outra aba/máquina salvou antes: recarregue (↻).' : ''}`;
      root().prepend(box);
      if (e instanceof AuthError) handleError(e);
    }
  }

  async function onChange(ev) {
    const el = ev.target.closest('[data-c]');
    if (!el) return;
    const c = el.dataset.c;
    try {
      if (c === 'project') await openProject(el.value, null);
      else if (c === 'target') await openProject(C.name, el.value);
      else if (c === 'mode') { C.draft.mode = el.value; schedulePreview(); }
      else if (c === 'filter') { C.filter = el.value; render(); }
    } catch (e) { handleError(e, root()); }
  }

  function onInput(ev) {
    if (ev.target.dataset.c !== 'q') return;
    C.q = ev.target.value;
    const pos = ev.target.selectionStart;
    $('#caps-body').innerHTML = body();
    const q = root().querySelector('[data-c="q"]'); if (q) { q.focus(); q.setSelectionRange(pos, pos); }
  }

  const r = $('#tab-caps');
  if (!r) return;
  r.addEventListener('click', onClick);
  r.addEventListener('change', onChange);
  r.addEventListener('input', onInput);
  loaders.caps = (force) => { if (force) { C.ov = null; C.view = null; } return loadCaps(force); };
  if (currentTab === 'caps') loaders.caps();
})();
