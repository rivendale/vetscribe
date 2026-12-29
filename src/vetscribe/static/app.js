/* VetScribe Local UI — Strict CSP, DOM-only rendering (zero innerHTML sinks). */
(() => {
  'use strict';

  const state = {
    documents: [],
    activeDoc: null,
    activePageIndex: 0,
    conditions: [],
    catalog: [],
    latestAudit: null,
    dirty: false,
    busyPages: new Set(),
    pendingSaves: new Set(),
    auditStale: false,
    failedDrafts: new Map(), // pageId -> { text, verified }
    lastHealthOk: false,
    planner: null,
    metaDirty: false,
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'className') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else if (v === true) node.setAttribute(k, '');
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === undefined || child === null || child === false) continue;
      node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function currentPage() {
    if (!state.activeDoc || !Array.isArray(state.activeDoc.pages)) return null;
    return state.activeDoc.pages[state.activePageIndex] || null;
  }

  function setLinkDisabled(linkEl, disabled, href = '#') {
    if (!linkEl) return;
    if (disabled) {
      linkEl.classList.add('disabled-link');
      linkEl.setAttribute('href', '#');
      linkEl.setAttribute('aria-disabled', 'true');
      linkEl.setAttribute('tabindex', '-1');
    } else {
      linkEl.classList.remove('disabled-link');
      linkEl.setAttribute('href', href);
      linkEl.removeAttribute('aria-disabled');
      linkEl.removeAttribute('tabindex');
    }
  }

  function extractErrorDetail(j, status) {
    if (!j || j.detail === undefined || j.detail === null) return `HTTP ${status}`;
    if (typeof j.detail === 'string') return j.detail;
    if (Array.isArray(j.detail)) {
      return j.detail.map((item) => (item && item.msg ? String(item.msg) : String(item))).join('; ');
    }
    return String(j.detail);
  }

  async function api(url, opts) {
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        detail = extractErrorDetail(j, resp.status);
      } catch {
        // leave default
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  function confirmDiscardIfDirty() {
    if (!state.dirty) return true;
    const ok = window.confirm('You have unsaved transcript edits on this page. Discard them?');
    if (ok) {
      const cur = currentPage();
      if (cur) state.failedDrafts.delete(cur.id);
    }
    return ok;
  }

  function showAuditStaleBanner(isStale) {
    state.auditStale = Boolean(isStale);
    const status = document.getElementById('auditStatus');
    if (status && state.latestAudit && state.auditStale) {
      status.textContent = 'OUTDATED: Vault or ratings changed since this audit — re-run audit before exporting for your VSO.';
    }
  }

  function markAuditStale() {
    if (state.latestAudit) {
      state.latestAudit.stale = true;
    }
    showAuditStaleBanner(true);
  }

  function showDemoBanner(message, variant = 'ok') {
    const banner = document.getElementById('demoStatusBanner');
    if (!banner) return;
    clearNode(banner);
    banner.className = variant === 'ok' ? 'demo-banner' : `demo-banner ${variant}`;
    banner.appendChild(el('span', { text: message }));
    banner.appendChild(
      el('button', {
        type: 'button',
        className: 'btn btn-secondary btn-sm',
        text: 'Dismiss',
        onclick: () => {
          clearNode(banner);
          banner.className = 'demo-banner hidden';
        },
      })
    );
  }

  function switchTab(name) {
    document.querySelectorAll('.tab').forEach((btn) => {
      const active = btn.dataset.tab === name;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('.panel').forEach((p) => {
      p.classList.toggle('active', p.id === `panel-${name}`);
    });
  }

  function setBadgeUnknown() {
    const badge = document.getElementById('localBadge');
    if (badge) {
      badge.textContent = 'LOCAL STATUS UNKNOWN';
      badge.className = 'badge-local lan';
    }
  }

  function renderHealth(data) {
    state.lastHealthOk = true;
    const llmPill = document.getElementById('llmPill');
    const ocrPill = document.getElementById('ocrPill');
    const vaultHint = document.getElementById('vaultPathHint');
    const badge = document.getElementById('localBadge');
    const isLan = data.llm_is_loopback === false;
    if (badge) {
      badge.textContent = isLan ? 'LOCAL + LAN LLM' : '100% LOCAL';
      badge.className = isLan ? 'badge-local lan' : 'badge-local';
    }
    if (data.llm && data.llm.available) {
      const count = (data.llm.models || []).length;
      const scope = isLan ? 'LAN' : 'Loopback';
      llmPill.textContent = `Local LLM (${scope}): Online (${count} model${count === 1 ? '' : 's'})`;
      llmPill.className = isLan ? 'pill warn' : 'pill ok';
    } else {
      llmPill.textContent = 'Local LLM: Offline (using fallback)';
      llmPill.className = 'pill warn';
    }
    if (data.tesseract_available) {
      ocrPill.textContent = 'Tesseract: Ready';
      ocrPill.className = 'pill ok';
    } else {
      ocrPill.textContent = 'Tesseract: Missing';
      ocrPill.className = 'pill warn';
    }
    vaultHint.textContent = `Isolated local vault: ${data.vault_dir}`;
    if (data.config) {
      document.getElementById('cfgBaseUrl').value = data.config.base_url || '';
      document.getElementById('cfgVisionModel').value = data.config.vision_model || '';
      document.getElementById('cfgReasoningModel').value = data.config.reasoning_model || '';
    }
  }

  function updateProgressBadgeOnly() {
    const doc = state.activeDoc;
    const progEl = document.getElementById('verifyProgress');
    if (!doc || !Array.isArray(doc.pages) || !progEl) return;
    const total = doc.pages.length;
    const verifiedCount = doc.pages.filter((p) => p.verified).length;
    progEl.textContent = `${verifiedCount} / ${total} verified`;
    progEl.className = verifiedCount === total ? 'pill ok' : 'pill warn';
  }

  function applyReturnedPageById(docId, updatedPage) {
    if (!state.activeDoc || state.activeDoc.id !== docId || !Array.isArray(state.activeDoc.pages)) {
      return -1;
    }
    const idx = state.activeDoc.pages.findIndex((p) => p.id === updatedPage.id);
    if (idx !== -1) {
      state.activeDoc.pages[idx] = updatedPage;
    }
    return idx;
  }

  function renderDocuments() {
    const host = document.getElementById('docList');
    clearNode(host);
    if (!state.documents.length) {
      host.appendChild(el('p', { className: 'muted', text: 'No documents in your vault yet. Upload a handwritten note or PDF on the left.' }));
      return;
    }
    for (const doc of state.documents) {
      const card = el(
        'div',
        { className: 'item-card' },
        el(
          'div',
          null,
          el('strong', { text: doc.title }),
          el('div', { className: 'muted', text: `${doc.doc_type} · ${doc.verified_pages}/${doc.page_count} page(s) verified` })
        ),
        el(
          'div',
          { className: 'row-gap' },
          el('button', {
            type: 'button',
            className: 'btn btn-primary btn-sm',
            text: 'Verify',
            onclick: async () => {
              const st = document.getElementById('uploadStatus');
              try {
                await openDocument(doc.id);
              } catch (err) {
                st.textContent = `Could not open document: ${err.message}`;
              }
            },
          }),
          el('button', {
            type: 'button',
            className: 'btn btn-danger btn-sm',
            text: 'Delete',
            onclick: async () => {
              if (!window.confirm(`Delete "${doc.title}" (scans, exports & linked audits) from your local vault?`)) return;
              const st = document.getElementById('uploadStatus');
              try {
                const delRes = await api(`/api/documents/${doc.id}`, { method: 'DELETE' });
                if (state.activeDoc && state.activeDoc.id === doc.id) {
                  for (const p of state.activeDoc.pages || []) {
                    state.failedDrafts.delete(p.id);
                    state.busyPages.delete(p.id);
                    state.pendingSaves.delete(p.id);
                  }
                  state.activeDoc = null;
                  state.activePageIndex = 0;
                  state.dirty = false;
                  renderActivePage();
                }
                if (delRes.purged_audits > 0) {
                  const latest = await api('/api/audit/latest').catch(() => ({ audit: null }));
                  state.latestAudit = latest.audit || null;
                  renderAudit(state.latestAudit);
                  if (!state.latestAudit) document.getElementById('auditStatus').textContent = '';
                } else {
                  markAuditStale();
                }
                st.textContent = delRes.warnings && delRes.warnings.length
                  ? `Deleted with warnings: ${delRes.warnings.join('; ')}`
                  : `Deleted "${doc.title}".`;
                await refreshDocuments().catch(() => {});
              } catch (err) {
                st.textContent = `Delete failed: ${err.message}`;
              }
            },
          })
        )
      );
      host.appendChild(card);
    }
  }

  async function refreshDocuments() {
    const data = await api('/api/documents');
    state.documents = data.documents || [];
    renderDocuments();
  }

  async function openDocument(docId) {
    if (state.pendingSaves.size > 0) {
      window.alert('A transcript save is still in progress. Please wait a moment before switching documents.');
      return;
    }
    if (!confirmDiscardIfDirty()) return;
    const data = await api(`/api/documents/${docId}`);
    // Re-check AFTER fetch resolves so edits started during the request are never clobbered.
    if (state.pendingSaves.size > 0) {
      window.alert('A transcript save started while loading. Kept current page open.');
      return;
    }
    if (!confirmDiscardIfDirty()) return;
    state.activeDoc = data.document;
    state.activePageIndex = 0;
    state.dirty = false;
    switchTab('verify');
    renderActivePage();
  }

  function renderActivePage(clearStatus = true) {
    const titleEl = document.getElementById('activeDocTitle');
    const progEl = document.getElementById('verifyProgress');
    const pageInd = document.getElementById('pageIndicator');
    const prevBtn = document.getElementById('prevPageBtn');
    const nextBtn = document.getElementById('nextPageBtn');
    const rerunBtn = document.getElementById('rerunOcrBtn');
    const dlLink = document.getElementById('downloadSearchablePdf');
    const scanImg = document.getElementById('scanImage');
    const scanEmpty = document.getElementById('scanEmpty');
    const editor = document.getElementById('transcriptEditor');
    const chk = document.getElementById('verifiedCheckbox');
    const saveBtn = document.getElementById('savePageBtn');
    const engBadge = document.getElementById('pageEngineBadge');
    const notesLine = document.getElementById('ocrNotesLine');
    const uncertainBox = document.getElementById('uncertainBox');
    if (clearStatus) {
      document.getElementById('savePageStatus').textContent = '';
    }

    const doc = state.activeDoc;
    if (!doc || !doc.pages || !doc.pages.length) {
      titleEl.textContent = 'Select a document in Vault & Scan';
      progEl.textContent = '0 / 0 verified';
      progEl.className = 'pill';
      pageInd.textContent = 'Page —';
      prevBtn.disabled = true;
      nextBtn.disabled = true;
      rerunBtn.disabled = true;
      setLinkDisabled(dlLink, true);
      scanImg.removeAttribute('src');
      scanImg.classList.add('hidden');
      scanEmpty.classList.remove('hidden');
      editor.value = '';
      editor.disabled = true;
      chk.checked = false;
      chk.disabled = true;
      saveBtn.disabled = true;
      engBadge.textContent = '—';
      notesLine.textContent = '';
      uncertainBox.classList.add('hidden');
      return;
    }

    const total = doc.pages.length;
    const verifiedCount = doc.pages.filter((p) => p.verified).length;
    const page = doc.pages[state.activePageIndex];
    const busy = state.busyPages.has(page.id);

    titleEl.textContent = doc.title;
    progEl.textContent = `${verifiedCount} / ${total} verified`;
    progEl.className = verifiedCount === total ? 'pill ok' : 'pill warn';
    pageInd.textContent = `Page ${page.page_number} of ${total}`;
    prevBtn.disabled = busy || state.activePageIndex <= 0;
    nextBtn.disabled = busy || state.activePageIndex >= total - 1;
    rerunBtn.disabled = busy;
    setLinkDisabled(dlLink, false, `/api/documents/${doc.id}/searchable.pdf`);

    scanImg.src = `/api/pages/${page.id}/image?t=${Date.now()}`;
    scanImg.classList.remove('hidden');
    scanEmpty.classList.add('hidden');

    const failedDraft = state.failedDrafts.get(page.id);
    editor.disabled = busy;
    editor.value = failedDraft ? failedDraft.text : (page.verified_text || '');
    chk.disabled = busy;
    chk.checked = failedDraft ? Boolean(failedDraft.verified) : Boolean(page.verified);
    if (failedDraft) {
      state.dirty = true;
    }
    saveBtn.disabled = busy;
    engBadge.textContent = page.ocr_engine || 'unknown';
    notesLine.textContent = page.ocr_notes || '';

    clearNode(uncertainBox);
    const spans = Array.isArray(page.uncertain_spans) ? page.uncertain_spans : [];
    if (spans.length) {
      uncertainBox.classList.remove('hidden');
      uncertainBox.appendChild(el('strong', { text: `${spans.length} uncertain marker(s) flagged — please check against original scan: ` }));
      uncertainBox.appendChild(el('span', { text: spans.slice(0, 12).join(', ') + (spans.length > 12 ? '…' : '') }));
    } else {
      uncertainBox.classList.add('hidden');
    }
  }

  async function refreshMath() {
    const data = await api('/api/rating/calculate');
    state.conditions = data.conditions || [];
    const s = data.summary || {};

    const list = document.getElementById('condList');
    clearNode(list);
    if (!state.conditions.length) {
      list.appendChild(el('p', { className: 'muted', text: 'No conditions added yet.' }));
    } else {
      for (const c of state.conditions) {
        const ext = c.extremity && c.extremity !== 'none' ? ` · ${c.extremity.replace('_', ' ')}` : '';
        const dc = c.dc_code ? ` (DC ${c.dc_code})` : '';
        list.appendChild(
          el(
            'div',
            { className: 'item-card' },
            el(
              'div',
              null,
              el('strong', { text: `${c.name}${dc}` }),
              el('div', { className: 'muted', text: `${c.rating_pct}%${ext}${c.service_connected ? '' : ' · Non-SC'}` })
            ),
            el('button', {
              type: 'button',
              className: 'btn btn-danger btn-sm',
              text: 'Remove',
              onclick: async (ev) => {
                ev.target.disabled = true;
                try {
                  await api(`/api/conditions/${c.id}`, { method: 'DELETE' });
                } catch (err) {
                  ev.target.disabled = false;
                  window.alert(`Could not remove condition: ${err.message}`);
                  return;
                }
                markAuditStale();
                await refreshMath().catch((err) => {
                  window.alert(`Condition removed, but display refresh failed: ${err.message}. Reload the page.`);
                });
              },
            })
          )
        );
      }
    }

    document.getElementById('finalRatingDisplay').textContent = `${s.final_rating ?? 0}%`;
    document.getElementById('rawCombinedDisplay').textContent = `Raw combined: ${s.raw_combined ?? 0}%` + (s.bilateral_applied ? ` · Bilateral factor (+10%): +${s.bilateral_bonus}` : '');
    document.getElementById('nextBracketDisplay').textContent =
      s.next_bracket_rating != null
        ? `${s.points_to_next_bracket} raw pt(s) to ${s.next_bracket_rating}% (approx. min single new rating: ${s.min_single_rating_for_next_bracket}%)`
        : 'Maximum 100% schedular evaluation reached.';

    const notesEl = document.getElementById('mathNotes');
    clearNode(notesEl);
    for (const n of Array.isArray(s.notes) ? s.notes : []) {
      notesEl.appendChild(el('div', { className: 'hint-line', text: n }));
    }
    document.getElementById('tdiuText').textContent = `${s.tdiu_eligible ? 'Threshold MET — ' : 'Not automatically met — '}${s.tdiu_reason || ''}`;
    document.getElementById('smcText').textContent = `${s.smc_s_eligible ? 'Potential match — ' : 'Not met — '}${s.smc_s_reason || ''}`;

    const stepsEl = document.getElementById('mathSteps');
    clearNode(stepsEl);
    for (const st of Array.isArray(s.steps) ? s.steps : []) {
      stepsEl.appendChild(el('li', { text: `${st.label}: ${st.prev_raw} + ${st.added_rating} -> exact ${st.exact_value} -> ${st.new_raw}%` }));
    }
  }

  function renderAudit(audit) {
    const host = document.getElementById('auditResults');
    const pdfLink = document.getElementById('downloadPacketPdf');
    const mdLink = document.getElementById('downloadPacketMd');
    clearNode(host);
    if (!audit) {
      setLinkDisabled(pdfLink, true);
      setLinkDisabled(mdLink, true);
      state.auditStale = false;
      host.appendChild(el('div', { className: 'card' }, el('p', { className: 'muted', text: 'Run an audit to map your verified notes against 38 CFR Part 4 criteria.' })));
      return;
    }

    setLinkDisabled(pdfLink, false, `/api/audit/${audit.id}/packet.pdf`);
    setLinkDisabled(mdLink, false, `/api/audit/${audit.id}/packet.md`);
    showAuditStaleBanner(Boolean(audit.stale));

    if (audit.stale) {
      host.appendChild(
        el('div', {
          className: 'uncertain-box',
          text: 'OUTDATED AUDIT: Your vault documents, transcripts, or rated conditions changed after this audit ran. Re-run the audit for current results (exported packets also carry an outdated warning).',
        })
      );
    }

    const summary = audit.rating_summary || {};
    host.appendChild(
      el(
        'div',
        { className: 'card' },
        el('h3', { text: `Audit Summary · Combined ${summary.final_rating ?? 0}% (raw ${summary.raw_combined ?? 0}%)` }),
        el('p', {
          className: 'muted',
          text: `Pages analyzed: ${audit.included_page_count}/${audit.total_page_count} (${audit.verified_page_count} verified) · Local LLM synthesis: ${audit.llm_status}`,
        })
      )
    );

    const matches = Array.isArray(audit.cfr_matches) ? audit.cfr_matches : [];
    if (!matches.length) {
      host.appendChild(el('div', { className: 'card' }, el('p', { className: 'muted', text: 'No deterministic CFR indicator matches found in the included transcripts yet.' })));
    } else {
      for (const m of matches) {
        if (!m || typeof m !== 'object') continue;
        const vTier = m.verified_highest_tier != null ? `${m.verified_highest_tier}% (verified)` : `${m.highest_matched_tier}% (UNVERIFIED ONLY)`;
        const card = el(
          'div',
          { className: 'card' },
          el('h3', { text: `${m.title} — DC ${m.dc_code} (${m.cfr_section}) · Possible evidence: ${vTier}` }),
          el('p', { className: 'muted', text: `Suggested DBQ: ${m.dbq_name}` })
        );
        for (const t of Array.isArray(m.matched_tiers) ? m.matched_tiers : []) {
          card.appendChild(el('strong', { text: `${t.pct}% criteria: ${t.summary}` }));
          for (const c of Array.isArray(t.citations) ? t.citations : []) {
            card.appendChild(
              el('div', {
                className: `quote-box${c.verified ? '' : ' unverified'}`,
                text: `[${c.doc_title}, p. ${c.page_number}, ${c.verified ? 'VERIFIED' : 'UNVERIFIED'}] "${c.quote}"`,
              })
            );
          }
        }
        if (Array.isArray(m.secondary_prompts) && m.secondary_prompts.length) {
          const ul = el('ul');
          for (const sp of m.secondary_prompts) ul.appendChild(el('li', { text: String(sp) }));
          card.appendChild(el('h3', { text: 'Potential Secondary Conditions (discuss with Doctor / VSO)' }));
          card.appendChild(ul);
        }
        host.appendChild(card);
      }
    }

    const llm = audit.llm_synthesis;
    if (llm && typeof llm === 'object' && !Array.isArray(llm)) {
      const card = el('div', { className: 'card' }, el('h2', { text: 'Local LLM Synthesis (UNVERIFIED DRAFT — Verify Every Quote)' }));
      if (llm.truncated) {
        card.appendChild(el('div', { className: 'uncertain-box', text: 'Input transcripts exceeded 18,000 characters and were truncated for local LLM synthesis.' }));
      }
      if (llm.executive_summary) card.appendChild(el('p', { text: `AI Draft Summary: ${String(llm.executive_summary)}` }));
      const reviews = Array.isArray(llm.condition_reviews) ? llm.condition_reviews : [];
      for (const rev of reviews) {
        if (!rev || typeof rev !== 'object') continue;
        card.appendChild(el('h3', { text: `${rev.condition || 'Condition'} (DC ${rev.dc_code || ''})` }));
        if (rev.observation) card.appendChild(el('p', { text: `AI Draft Observation: ${String(rev.observation)}` }));
        const cqs = Array.isArray(rev.checked_quotes) ? rev.checked_quotes : [];
        for (const cq of cqs) {
          if (!cq || typeof cq !== 'object') continue;
          const label = cq.quote_verified
            ? `QUOTE VERIFIED (${cq.source_doc}, p. ${cq.source_page})`
            : cq.matched_in_corpus
              ? `UNVERIFIED SOURCE PAGE (${cq.source_doc}, p. ${cq.source_page})`
              : 'UNVERIFIED QUOTE — CHECK SOURCE';
          card.appendChild(
            el('div', {
              className: `quote-box${cq.quote_verified ? '' : ' unverified'}`,
              text: `[${label}] "${cq.quote || ''}"`,
            })
          );
        }
      }
      const bullets = Array.isArray(llm.statement_draft_bullets) ? llm.statement_draft_bullets : [];
      if (bullets.length) {
        card.appendChild(el('h3', { text: 'Draft VA Form 21-4138 Talking Points (UNVERIFIED AI DRAFT)' }));
        const ul = el('ul');
        for (const b of bullets) ul.appendChild(el('li', { text: String(b) }));
        card.appendChild(ul);
      }
      host.appendChild(card);
    }
  }

  function renderCatalog() {
    const host = document.getElementById('cfrCatalogList');
    clearNode(host);
    for (const item of state.catalog) {
      const details = el(
        'details',
        { className: 'item-card block' },
        el('summary', null, el('strong', { text: `DC ${item.dc_code} — ${item.title}` }), ` (${item.cfr_section})`),
        el('div', { className: 'muted', text: `Category: ${item.category} · DBQ: ${item.dbq_name}` })
      );
      const ul = el('ul');
      for (const t of Array.isArray(item.tiers) ? item.tiers : []) {
        ul.appendChild(el('li', { text: `${t.pct}%: ${t.summary}` }));
      }
      details.appendChild(ul);
      host.appendChild(details);
    }
  }

  // --- Tab 5: Claim & Appointments Planner (DOM-only, zero innerHTML) ---

  const APPT_STATUS_OPTIONS = [
    ['not_booked', 'Not Booked'],
    ['requested', 'Requested'],
    ['scheduled', 'Scheduled'],
    ['completed', 'Completed'],
    ['blue_button_imported', 'Blue Button Imported'],
  ];

  const EV_FLAGS = [
    ['has_in_service_hook', 'In-Service Hook', false],
    ['has_current_diagnosis', 'Current Diagnosis', false],
    ['has_objective_test', 'Objective Test/MRI', false],
    ['needs_nexus', 'Nexus Needed', true],
    ['has_nexus', 'Nexus Ready', false],
    ['has_lay_statement', 'Lay Statement', false],
  ];

  async function refreshPlanner() {
    const data = await api('/api/planner/summary');
    state.planner = data;
    renderPlanner(data);
  }

  function renderPlanner(data) {
    if (!data) return;
    const meta = data.meta || {};
    const itf = data.itf || {};
    const itfDateInput = document.getElementById('metaItfDate');
    const clinicInput = document.getElementById('metaPreferredClinic');
    const notesInput = document.getElementById('metaNotes');
    if (!state.metaDirty) {
      if (itfDateInput) itfDateInput.value = meta.itf_filed_date || '';
      if (clinicInput) clinicInput.value = meta.preferred_clinic || '';
      if (notesInput) notesInput.value = meta.notes || '';
    }

    const pill = document.getElementById('itfCountdownPill');
    if (pill) {
      if (!itf.filed) {
        pill.textContent = 'ITF not recorded (file 21-0966)';
        pill.className = 'pill warn';
      } else if (itf.status === 'expired') {
        pill.textContent = `ITF EXPIRED (${itf.expires_date})`;
        pill.className = 'pill bad';
      } else if (itf.status === 'urgent') {
        pill.textContent = `ITF: ${itf.days_remaining}d left (expires ${itf.expires_date})`;
        pill.className = 'pill bad';
      } else if (itf.status === 'warning') {
        pill.textContent = `ITF: ${itf.days_remaining}d left (expires ${itf.expires_date})`;
        pill.className = 'pill warn';
      } else {
        pill.textContent = `ITF: ${itf.days_remaining}d left (expires ${itf.expires_date})`;
        pill.className = 'pill ok';
      }
    }

    const bbHint = document.getElementById('blueButtonHint');
    if (bbHint) {
      const bbCount = Array.isArray(data.blue_button_docs) ? data.blue_button_docs.length : 0;
      bbHint.textContent = `VA Blue Button PDFs ingested in Vault: ${bbCount} (select Record Type "VA My HealtheVet Blue Button PDF" in Tab 1).`;
    }

    // Appointments list
    const apptHost = document.getElementById('apptList');
    if (apptHost) {
      clearNode(apptHost);
      const appts = Array.isArray(data.appointments) ? data.appointments : [];
      if (!appts.length) {
        apptHost.appendChild(el('p', { className: 'muted', text: 'No appointments tracked yet. Add your first consult above.' }));
      } else {
        for (const a of appts) {
          const ma = a.mission_act || {};
          const maClass = ma.eligible ? 'pill warn' : 'pill';
          const statusSel = el(
            'select',
            {
              className: 'status-select',
              'aria-label': `Status for ${a.title}`,
            },
            ...APPT_STATUS_OPTIONS.map(([val, label]) => {
              const opt = el('option', { value: val, text: label });
              if (val === a.status) opt.selected = true;
              return opt;
            })
          );
          const reqInput = el('input', {
            type: 'date',
            className: 'status-select',
            'aria-label': `Requested date for ${a.title}`,
            value: a.requested_date || '',
            title: 'Requested date (MISSION Act)',
          });
          const schedInput = el('input', {
            type: 'datetime-local',
            className: 'status-select',
            'aria-label': `Scheduled datetime for ${a.title}`,
            value: a.scheduled_at || '',
            title: 'Scheduled date & time',
          });
          const saveApptBtn = el('button', {
            type: 'button',
            className: 'btn btn-primary btn-sm',
            text: 'Save',
            onclick: async () => {
              if (statusSel.value === 'scheduled' && !schedInput.value) {
                window.alert('Enter a Scheduled Date & Time before setting status to Scheduled.');
                return;
              }
              saveApptBtn.disabled = true;
              try {
                await api(`/api/planner/appointments/${a.id}`, {
                  method: 'PATCH',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    status: statusSel.value,
                    requested_date: reqInput.value,
                    scheduled_at: schedInput.value,
                  }),
                });
                await refreshPlanner();
              } catch (err) {
                window.alert(`Could not update appointment: ${err.message}`);
                await refreshPlanner().catch(() => {});
              } finally {
                saveApptBtn.disabled = false;
              }
            },
          });

          const metaBits = [a.care_type.replace('_', ' ')];
          if (a.clinic) metaBits.push(a.clinic);
          if (a.phone) metaBits.push(a.phone);

          const controls = el(
            'div',
            { className: 'appt-controls' },
            statusSel,
            reqInput,
            schedInput,
            saveApptBtn,
            ma.label ? el('span', { className: maClass, text: ma.label }) : null,
            a.scheduled_at
              ? el('a', {
                  className: 'btn btn-secondary btn-sm',
                  href: `/api/planner/appointments/${a.id}/calendar.ics`,
                  text: '.ics',
                })
              : null,
            el('button', {
              type: 'button',
              className: 'btn btn-danger btn-sm',
              text: 'Delete',
              onclick: async () => {
                if (!window.confirm(`Delete appointment "${a.title}"?`)) return;
                try {
                  await api(`/api/planner/appointments/${a.id}`, { method: 'DELETE' });
                  await refreshPlanner();
                } catch (err) {
                  window.alert(`Could not delete appointment: ${err.message}`);
                }
              },
            })
          );

          apptHost.appendChild(
            el(
              'div',
              { className: 'item-card block' },
              el(
                'div',
                { className: 'row-between wrap-gap' },
                el(
                  'div',
                  null,
                  el('strong', { text: a.title }),
                  el('div', { className: 'muted', text: metaBits.join(' · ') })
                ),
                controls
              ),
              a.notes ? el('div', { className: 'muted', text: a.notes }) : null
            )
          );
        }
      }
    }

    // Evidence matrix
    const evHost = document.getElementById('evList');
    if (evHost) {
      clearNode(evHost);
      const items = Array.isArray(data.evidence_items) ? data.evidence_items : [];
      if (!items.length) {
        evHost.appendChild(el('p', { className: 'muted', text: 'No conditions in your evidence matrix yet.' }));
      } else {
        for (const evItem of items) {
          const badges = EV_FLAGS.map(([key, label, isWarn]) => {
            const on = Boolean(evItem[key]);
            const cls = on ? (isWarn ? 'ev-toggle warn' : 'ev-toggle on') : 'ev-toggle';
            return el('button', {
              type: 'button',
              className: cls,
              'aria-pressed': on ? 'true' : 'false',
              text: `${on ? '✓ ' : ''}${label}`,
              onclick: async () => {
                try {
                  await api(`/api/planner/evidence/${evItem.id}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ [key]: !on }),
                  });
                  await refreshPlanner();
                } catch (err) {
                  window.alert(`Could not toggle flag: ${err.message}`);
                }
              },
            });
          });
          const dcLabel = evItem.dc_code ? ` (DC ${evItem.dc_code})` : '';
          evHost.appendChild(
            el(
              'div',
              { className: 'item-card block' },
              el(
                'div',
                { className: 'row-between wrap-gap' },
                el(
                  'div',
                  null,
                  el('strong', { text: `${evItem.condition_name}${dcLabel}` }),
                  el('div', { className: 'muted', text: `${evItem.claim_type} · target ${evItem.target_pct}%` })
                ),
                el('button', {
                  type: 'button',
                  className: 'btn btn-danger btn-sm',
                  text: 'Delete',
                  onclick: async () => {
                    if (!window.confirm(`Remove "${evItem.condition_name}" from matrix?`)) return;
                    try {
                      await api(`/api/planner/evidence/${evItem.id}`, { method: 'DELETE' });
                      await refreshPlanner();
                    } catch (err) {
                      window.alert(`Could not remove condition: ${err.message}`);
                    }
                  },
                })
              ),
              el('div', { className: 'badge-row' }, ...badges),
              evItem.notes ? el('div', { className: 'muted', text: evItem.notes }) : null
            )
          );
        }
      }
    }

    // Symptom diary
    const symHost = document.getElementById('symList');
    if (symHost) {
      clearNode(symHost);
      const logs = Array.isArray(data.symptom_logs) ? data.symptom_logs : [];
      if (!logs.length) {
        symHost.appendChild(el('p', { className: 'muted', text: 'No symptom or flare-up entries logged yet.' }));
      } else {
        for (const s of logs) {
          const tags = s.impact_tags ? ` [${s.impact_tags}]` : '';
          symHost.appendChild(
            el(
              'div',
              { className: 'item-card' },
              el(
                'div',
                null,
                el('strong', { text: `${s.entry_date} · ${s.condition_name} (${s.severity}/10)` }),
                el('div', { className: 'muted', text: `${tags}${s.notes ? ` ${s.notes}` : ''}`.trim() || 'No details recorded.' })
              ),
              el('button', {
                type: 'button',
                className: 'btn btn-danger btn-sm',
                text: 'Delete',
                onclick: async () => {
                  if (!window.confirm(`Delete symptom log entry from ${s.entry_date}?`)) return;
                  try {
                    await api(`/api/planner/symptoms/${s.id}`, { method: 'DELETE' });
                    await refreshPlanner();
                  } catch (err) {
                    window.alert(`Could not delete symptom log: ${err.message}`);
                  }
                },
              })
            )
          );
        }
      }
    }
  }

  async function init() {
    window.addEventListener('beforeunload', (ev) => {
      if (state.dirty) {
        ev.preventDefault();
        ev.returnValue = '';
      }
    });

    document.querySelectorAll('.tab').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    document.getElementById('transcriptEditor').addEventListener('input', () => {
      state.dirty = true;
    });
    document.getElementById('verifiedCheckbox').addEventListener('change', () => {
      state.dirty = true;
    });

    document.getElementById('downloadSearchablePdf').addEventListener('click', (ev) => {
      const link = ev.currentTarget;
      if (link.classList.contains('disabled-link')) {
        ev.preventDefault();
        return;
      }
      if (state.dirty && !window.confirm('You have unsaved edits on this page. The downloaded PDF will use the last SAVED transcript. Continue?')) {
        ev.preventDefault();
      }
    });

    for (const id of ['downloadPacketPdf', 'downloadPacketMd']) {
      document.getElementById(id).addEventListener('click', (ev) => {
        const link = ev.currentTarget;
        if (link.classList.contains('disabled-link')) {
          ev.preventDefault();
          return;
        }
        if (state.auditStale && !window.confirm('This audit is outdated (vault or ratings changed since it ran). Export anyway with an OUTDATED warning?')) {
          ev.preventDefault();
        }
      });
    }

    document.getElementById('toggleSettingsBtn').addEventListener('click', () => {
      document.getElementById('settingsDrawer').classList.toggle('hidden');
    });

    const loadSampleBtn = document.getElementById('loadSampleBtn');
    if (loadSampleBtn) {
      loadSampleBtn.addEventListener('click', async () => {
        loadSampleBtn.disabled = true;
        let seeded = null;
        try {
          seeded = await api('/api/demo/seed', { method: 'POST' });
        } catch (err) {
          showDemoBanner(`Could not load sample data: ${err.message}`, 'error');
          loadSampleBtn.disabled = false;
          return;
        }
        try {
          if (seeded.created_count > 0) {
            markAuditStale();
          }
          await Promise.all([refreshDocuments(), refreshMath(), refreshPlanner()]);
          if (seeded.already_seeded) {
            showDemoBanner(
              'Sample data ([SAMPLE]) is already loaded — no duplicate records added.',
              'warn'
            );
          } else {
            const c = seeded.created || {};
            showDemoBanner(
              `Loaded [SAMPLE] fictional demo data (${c.conditions || 0} condition, ${c.appointments || 0} appointment, ${c.symptom_logs || 0} symptom log, ${c.evidence_items || 0} evidence item).`,
              'ok'
            );
          }
        } catch (err) {
          showDemoBanner(`Sample data saved, but refreshing the view failed: ${err.message}`, 'warn');
        } finally {
          loadSampleBtn.disabled = false;
        }
      });
    }

    document.getElementById('saveConfigBtn').addEventListener('click', async () => {
      const status = document.getElementById('cfgStatus');
      status.textContent = 'Checking endpoint…';
      try {
        const res = await api('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            base_url: document.getElementById('cfgBaseUrl').value,
            vision_model: document.getElementById('cfgVisionModel').value,
            reasoning_model: document.getElementById('cfgReasoningModel').value,
          }),
        });
        status.textContent = res.probe && res.probe.available ? 'Connected!' : `Saved (offline: ${res.probe ? res.probe.error : 'unreachable'})`;
        await api('/api/health').then(renderHealth).catch(setBadgeUnknown);
      } catch (err) {
        status.textContent = `Blocked: ${err.message}`;
      }
    });

    document.getElementById('uploadForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const status = document.getElementById('uploadStatus');
      const btn = document.getElementById('uploadBtn');
      const fileInput = document.getElementById('uploadFile');
      if (!fileInput.files || !fileInput.files[0]) return;
      const fd = new FormData();
      fd.append('file', fileInput.files[0]);
      fd.append('title', document.getElementById('uploadTitle').value);
      fd.append('doc_type', document.getElementById('uploadType').value);
      fd.append('ocr_engine', document.getElementById('uploadEngine').value);
      btn.disabled = true;
      status.textContent = 'Ingesting & transcribing locally…';
      try {
        const res = await api('/api/documents', { method: 'POST', body: fd });
        status.textContent = `Saved "${res.document.title}" (${res.document.page_count} page(s)).`;
        fileInput.value = '';
        document.getElementById('uploadTitle').value = '';
        markAuditStale();
        await refreshDocuments().catch(() => {
          status.textContent += ' (refresh failed — reload list)';
        });
        if (!state.dirty && state.pendingSaves.size === 0) {
          await openDocument(res.document.id).catch(() => {});
        }
      } catch (err) {
        status.textContent = `Error: ${err.message}`;
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById('prevPageBtn').addEventListener('click', () => {
      if (state.pendingSaves.size > 0) return;
      if (state.activePageIndex > 0 && confirmDiscardIfDirty()) {
        state.activePageIndex--;
        state.dirty = false;
        renderActivePage();
      }
    });
    document.getElementById('nextPageBtn').addEventListener('click', () => {
      if (state.pendingSaves.size > 0) return;
      if (state.activeDoc && state.activePageIndex < state.activeDoc.pages.length - 1 && confirmDiscardIfDirty()) {
        state.activePageIndex++;
        state.dirty = false;
        renderActivePage();
      }
    });
    document.getElementById('zoomToggleBtn').addEventListener('click', () => {
      document.getElementById('scanFrame').classList.toggle('zoomed');
    });

    document.getElementById('rerunOcrBtn').addEventListener('click', async () => {
      const doc = state.activeDoc;
      const page = currentPage();
      if (!doc || !page) return;
      const stashedText = document.getElementById('transcriptEditor').value;
      const stashedChecked = document.getElementById('verifiedCheckbox').checked;
      const wasDirty = state.dirty;
      if (!confirmDiscardIfDirty()) return;
      const isProtected = Boolean(page.verified) || Boolean(page.manually_edited);
      const replaceVerified = isProtected
        ? window.confirm(
            'This page has a verified or hand-edited saved transcript. Click OK to replace it with new OCR (clears verified badge), or Cancel to keep your saved text and update raw OCR only.'
          )
        : false;
      const targetDocId = doc.id;
      const targetPageId = page.id;
      const saveStatus = document.getElementById('savePageStatus');
      state.busyPages.add(targetPageId);
      renderActivePage(false);
      saveStatus.textContent = 'Re-running OCR…';
      try {
        const engine = document.getElementById('uploadEngine').value || 'auto';
        const res = await api(
          `/api/pages/${targetPageId}/ocr?engine=${encodeURIComponent(engine)}&replace_verified=${replaceVerified ? 'true' : 'false'}`,
          { method: 'POST' }
        );
        const updatedIdx = applyReturnedPageById(targetDocId, res.page);
        state.busyPages.delete(targetPageId);
        const cur = currentPage();
        if (cur && cur.id === targetPageId) {
          if (res.ocr_ok) {
            state.failedDrafts.delete(targetPageId);
            state.dirty = false;
          } else if (wasDirty) {
            state.failedDrafts.set(targetPageId, { text: stashedText, verified: stashedChecked });
            state.dirty = true;
          }
          renderActivePage(false);
          saveStatus.textContent = res.ocr_ok ? 'OCR updated.' : 'OCR failed — existing transcript kept intact.';
        } else if (updatedIdx !== -1) {
          // NEVER re-render editor when user is viewing a different page.
          updateProgressBadgeOnly();
        }
        if (res.ocr_ok && (!isProtected || replaceVerified)) markAuditStale();
      } catch (err) {
        state.busyPages.delete(targetPageId);
        const cur = currentPage();
        if (cur && cur.id === targetPageId) {
          if (wasDirty) {
            state.failedDrafts.set(targetPageId, { text: stashedText, verified: stashedChecked });
            state.dirty = true;
          }
          renderActivePage(false);
          saveStatus.textContent = `Error: ${err.message}`;
        }
      }
    });

    document.getElementById('savePageBtn').addEventListener('click', async () => {
      const doc = state.activeDoc;
      const page = currentPage();
      if (!doc || !page) return;
      const targetDocId = doc.id;
      const targetPageId = page.id;
      const textToSave = document.getElementById('transcriptEditor').value;
      const checkedToSave = document.getElementById('verifiedCheckbox').checked;
      const saveStatus = document.getElementById('savePageStatus');
      state.busyPages.add(targetPageId);
      state.pendingSaves.add(targetPageId);
      renderActivePage(false);
      document.getElementById('transcriptEditor').value = textToSave;
      document.getElementById('verifiedCheckbox').checked = checkedToSave;
      saveStatus.textContent = 'Saving…';
      try {
        const res = await api(`/api/pages/${targetPageId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            verified_text: textToSave,
            verified: checkedToSave,
          }),
        });
        state.failedDrafts.delete(targetPageId);
        const updatedIdx = applyReturnedPageById(targetDocId, res.page);
        state.busyPages.delete(targetPageId);
        state.pendingSaves.delete(targetPageId);
        const cur = currentPage();
        if (cur && cur.id === targetPageId) {
          state.dirty = false;
          renderActivePage(false);
          saveStatus.textContent = res.page.verified ? 'Saved & marked verified!' : 'Draft saved.';
        } else if (updatedIdx !== -1) {
          // NEVER re-render editor when user is viewing a different page.
          updateProgressBadgeOnly();
        }
        markAuditStale();
        await refreshDocuments().catch(() => {});
      } catch (err) {
        state.failedDrafts.set(targetPageId, { text: textToSave, verified: checkedToSave });
        state.busyPages.delete(targetPageId);
        state.pendingSaves.delete(targetPageId);
        const cur = currentPage();
        if (cur && cur.id === targetPageId) {
          state.dirty = true;
          renderActivePage(false);
          saveStatus.textContent = `Save failed (edits kept locally): ${err.message}`;
        }
      }
    });

    document.getElementById('condForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const submitBtn = ev.target.querySelector('button[type="submit"]');
      if (submitBtn.disabled) return;
      submitBtn.disabled = true;
      try {
        await api('/api/conditions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: document.getElementById('condName').value,
            dc_code: document.getElementById('condDc').value,
            rating_pct: Number(document.getElementById('condPct').value),
            extremity: document.getElementById('condExtremity').value,
            service_connected: document.getElementById('condSc').checked,
          }),
        });
      } catch (err) {
        window.alert(`Could not add condition: ${err.message}`);
        submitBtn.disabled = false;
        return;
      }
      document.getElementById('condName').value = '';
      document.getElementById('condDc').value = '';
      markAuditStale();
      await refreshMath().catch((err) => {
        window.alert(`Condition saved, but display refresh failed: ${err.message}. Reload the page.`);
      });
      submitBtn.disabled = false;
    });

    document.getElementById('runAuditBtn').addEventListener('click', async () => {
      const status = document.getElementById('auditStatus');
      const btn = document.getElementById('runAuditBtn');
      btn.disabled = true;
      status.textContent = 'Running deterministic VA math & 38 CFR Part 4 evidence audit…';
      try {
        const res = await api('/api/audit/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            verified_only: document.getElementById('auditVerifiedOnly').checked,
            use_llm: document.getElementById('auditUseLlm').checked,
          }),
        });
        state.latestAudit = res.audit;
        renderAudit(res.audit);
        if (!res.audit.stale) {
          status.textContent = `Audit complete (${res.audit.llm_status}).`;
        }
      } catch (err) {
        status.textContent = `Error: ${err.message}`;
      } finally {
        btn.disabled = false;
      }
    });

    const symDateInput = document.getElementById('symDate');
    if (symDateInput && !symDateInput.value) {
      const now = new Date();
      const pad = (n) => String(n).padStart(2, '0');
      symDateInput.value = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    }

    for (const id of ['metaItfDate', 'metaPreferredClinic', 'metaNotes']) {
      const node = document.getElementById(id);
      if (node) node.addEventListener('input', () => { state.metaDirty = true; });
    }

    document.getElementById('plannerMetaForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const status = document.getElementById('metaStatus');
      status.textContent = 'Saving…';
      try {
        await api('/api/planner/meta', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            itf_filed_date: document.getElementById('metaItfDate').value,
            preferred_clinic: document.getElementById('metaPreferredClinic').value,
            notes: document.getElementById('metaNotes').value,
          }),
        });
        state.metaDirty = false;
        status.textContent = 'Saved.';
        await refreshPlanner();
      } catch (err) {
        status.textContent = `Error: ${err.message}`;
      }
    });

    document.getElementById('apptForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const btn = ev.target.querySelector('button[type="submit"]');
      btn.disabled = true;
      try {
        await api('/api/planner/appointments', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            title: document.getElementById('apptTitle').value,
            clinic: document.getElementById('apptClinic').value,
            care_type: document.getElementById('apptCareType').value,
            status: document.getElementById('apptStatus').value,
            requested_date: document.getElementById('apptRequestedDate').value,
            scheduled_at: document.getElementById('apptScheduledAt').value,
            phone: document.getElementById('apptPhone').value,
            notes: document.getElementById('apptNotes').value,
          }),
        });
        ev.target.reset();
        await refreshPlanner();
      } catch (err) {
        window.alert(`Could not add appointment: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById('evForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const btn = ev.target.querySelector('button[type="submit"]');
      btn.disabled = true;
      try {
        await api('/api/planner/evidence', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            condition_name: document.getElementById('evCondition').value,
            dc_code: document.getElementById('evDc').value,
            claim_type: document.getElementById('evClaimType').value,
            target_pct: Number(document.getElementById('evTargetPct').value),
            needs_nexus: document.getElementById('evClaimType').value === 'secondary',
            notes: document.getElementById('evNotes').value,
          }),
        });
        ev.target.reset();
        await refreshPlanner();
      } catch (err) {
        window.alert(`Could not add evidence item: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById('symForm').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const btn = ev.target.querySelector('button[type="submit"]');
      btn.disabled = true;
      try {
        await api('/api/planner/symptoms', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            entry_date: document.getElementById('symDate').value,
            condition_name: document.getElementById('symCondition').value,
            severity: Number(document.getElementById('symSeverity').value),
            impact_tags: document.getElementById('symTags').value,
            notes: document.getElementById('symNotes').value,
          }),
        });
        document.getElementById('symCondition').value = '';
        document.getElementById('symTags').value = '';
        document.getElementById('symNotes').value = '';
        await refreshPlanner();
      } catch (err) {
        window.alert(`Could not save symptom log: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });

    // Load panels independently so one failure doesn't blank the entire workspace.
    const results = await Promise.allSettled([
      api('/api/health').then(renderHealth).catch((err) => {
        setBadgeUnknown();
        throw err;
      }),
      refreshDocuments(),
      refreshMath(),
      refreshPlanner(),
      api('/api/cfr/catalog').then((cat) => {
        state.catalog = cat.catalog || [];
        renderCatalog();
      }),
      api('/api/audit/latest').then((latest) => {
        state.latestAudit = latest.audit || null;
        renderAudit(state.latestAudit);
      }),
    ]);
    const failures = results.filter((r) => r.status === 'rejected');
    if (failures.length) {
      const pill = document.getElementById('llmPill');
      if (pill && !state.lastHealthOk) {
        pill.textContent = `Partial init error (${failures.length})`;
        pill.className = 'pill warn';
      }
    }
  }

  init().catch((err) => {
    setBadgeUnknown();
    const pill = document.getElementById('llmPill');
    if (pill) {
      pill.textContent = `Init error: ${err.message}`;
      pill.className = 'pill bad';
    }
  });
})();
