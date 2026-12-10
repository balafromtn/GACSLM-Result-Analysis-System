/**
 * app.js — Frontend logic for GACSLM7 Results Scraper
 */

if (typeof window !== 'undefined' && typeof document !== 'undefined') {
const API_BASE = window.location.origin;

// ── Light Theme (Permanent Default) ──────────────────────────────
document.documentElement.setAttribute('data-theme', 'light');
try { localStorage.removeItem('theme'); } catch (_) {}

// ── DOM Elements ─────────────────────────────────────────────────
const dropzone = document.getElementById('dropzone');
const fileInput = document.getElementById('fileInput');
const dropzoneUploading = document.getElementById('dropzoneUploading');
const uploadResult = document.getElementById('uploadResult');
const uploadMessage = document.getElementById('uploadMessage');
const scrapeBtn = document.getElementById('scrapeBtn');
const progressPanel = document.getElementById('progressPanel');
const statDone = document.getElementById('statDone');
const statTotal = document.getElementById('statTotal');
const statCurrent = document.getElementById('statCurrent');
const progressPercent = document.getElementById('progressPercent');
const progressBarFill = document.getElementById('progressBarFill');
const studentList = document.getElementById('studentList');
const resultsSection = document.getElementById('resultsSection');
const resultsTableHead = document.getElementById('resultsTableHead');
const resultsTableBody = document.getElementById('resultsTableBody');
const downloadBtn = document.getElementById('downloadBtn');
const cursorGlow = document.getElementById('cursorGlow');
const askAiBtn = document.getElementById('askAiBtn');
const aiChatModal = document.getElementById('aiChatModal');
const closeChatBtn = document.getElementById('closeChatBtn');
const chatForm = document.getElementById('chatForm');
const chatInput = document.getElementById('chatInput');
const chatBody = document.getElementById('chatBody');
let uploadedStudents = [];
let pollInterval = null;


// ── Cursor Glow Tracking ────────────────────────────────────────
let mouseX = window.innerWidth / 2;
let mouseY = window.innerHeight / 2;
let glowX = mouseX;
let glowY = mouseY;
let cursorVisible = false;

document.addEventListener('mousemove', (e) => {
    mouseX = e.clientX;
    mouseY = e.clientY;
    if (!cursorVisible) {
        cursorVisible = true;
        cursorGlow.style.opacity = '1';
    }
});

// Receive mouse coordinates from report iframe
window.addEventListener('message', (e) => {
    if (e.data && e.data.type === 'iframe-mousemove') {
        const iframe = document.getElementById('reportIframe');
        if (iframe) {
            const rect = iframe.getBoundingClientRect();
            mouseX = e.data.clientX + rect.left;
            mouseY = e.data.clientY + rect.top;
            if (!cursorVisible) {
                cursorVisible = true;
                cursorGlow.style.opacity = '1';
            }
        }
    }
});

// Detect when the mouse leaves the entire browser window
document.addEventListener('mouseout', (e) => {
    if (e.relatedTarget === null) {
        cursorVisible = false;
        cursorGlow.style.opacity = '0';
    }
});

// Detect when it comes back
document.addEventListener('mouseenter', () => {
    cursorVisible = true;
    cursorGlow.style.opacity = '1';
});

function animateCursor() {
    // Smooth interpolation (easing)
    glowX += (mouseX - glowX) * 0.15;
    glowY += (mouseY - glowY) * 0.15;
    
    // Hardware-accelerated movement for buttery smooth 60fps
    cursorGlow.style.transform = `translate3d(${glowX}px, ${glowY}px, 0)`;
    
    requestAnimationFrame(animateCursor);
}
requestAnimationFrame(animateCursor);




// ── Drag & Drop ──────────────────────────────────────────────────
dropzone.addEventListener('click', () => fileInput.click());

dropzone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropzone.classList.add('drag-over');
});

dropzone.addEventListener('dragleave', (e) => {
    e.preventDefault();
    dropzone.classList.remove('drag-over');
});

dropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('drag-over');
    if (e.dataTransfer.files.length > 0) handleFile(e.dataTransfer.files[0]);
});

fileInput.addEventListener('change', (e) => {
    if (e.target.files.length > 0) handleFile(e.target.files[0]);
});


// ── File Upload ──────────────────────────────────────────────────
async function handleFile(file) {
    const ext = file.name.substring(file.name.lastIndexOf('.')).toLowerCase();
    if (!['.xlsx', '.csv'].includes(ext)) {
        showError('Please upload a .xlsx or .csv file.');
        return;
    }

    dropzone.querySelector('.dropzone-content').style.display = 'none';
    dropzoneUploading.style.display = 'flex';
    uploadResult.style.display = 'none';

    const formData = new FormData();
    formData.append('file', file);

    try {
        const res = await fetch(`${API_BASE}/upload`, { method: 'POST', body: formData });
        if (!res.ok) { const err = await res.json(); throw new Error(err.detail || 'Upload failed'); }

        const data = await res.json();
        uploadedStudents = data.students;

        dropzone.style.display = 'none';
        dropzoneUploading.style.display = 'none';
        uploadResult.style.display = 'block';
        uploadMessage.textContent = data.message;

        scrapeBtn.disabled = false;
        progressPanel.style.display = 'none';
        resultsSection.style.display = 'none';
        studentList.innerHTML = '';
    } catch (err) {
        dropzone.querySelector('.dropzone-content').style.display = 'block';
        dropzoneUploading.style.display = 'none';
        showError(err.message);
    }
}


// ── Start Scraping ───────────────────────────────────────────────
scrapeBtn.addEventListener('click', async () => {
    scrapeBtn.disabled = true;
    scrapeBtn.innerHTML = `<div class="spinner" style="width:20px;height:20px;border-width:2px;"></div> Scraping...`;

    progressPanel.style.display = 'block';
    resultsSection.style.display = 'none';
    studentList.innerHTML = '';
    statDone.textContent = '0';
    statTotal.textContent = uploadedStudents.length;
    progressPercent.textContent = '0%';
    progressBarFill.style.width = '0%';

    uploadedStudents.forEach((s) => addStudentItem(s.reg_no, 'pending'));

    try {
        const res = await fetch(`${API_BASE}/scrape`, { method: 'POST' });
        if (!res.ok) { const err = await res.json(); throw new Error(err.detail || 'Failed to start scraping'); }
        startPolling();
    } catch (err) {
        showError(err.message);
        resetScrapeBtn();
    }
});


// ── Status Polling ───────────────────────────────────────────────
function startPolling() {
    if (pollInterval) clearInterval(pollInterval);
    pollInterval = setInterval(async () => {
        try {
            const res = await fetch(`${API_BASE}/status`);
            const data = await res.json();
            updateProgress(data);
            if (data.completed) {
                clearInterval(pollInterval);
                pollInterval = null;
                onScrapingComplete(data);
            }
        } catch (err) { console.error('Polling error:', err); }
    }, 1000);
}

function updateProgress(data) {
    const { total, done, current, failed, success } = data;
    const percent = total > 0 ? Math.round((done / total) * 100) : 0;

    statDone.textContent = done;
    statTotal.textContent = total;
    statCurrent.textContent = current || '—';
    progressPercent.textContent = `${percent}%`;
    progressBarFill.style.width = `${percent}%`;

    const successSet = new Set(success);
    const failedRegNos = new Set(failed.map(f => typeof f === 'string' ? f : f.reg_no));

    studentList.querySelectorAll('.student-item').forEach((item) => {
        const reg = item.dataset.reg;
        if (successSet.has(reg)) {
            updateStudentItem(item, 'success', null);
        } else if (failedRegNos.has(reg)) {
            const failEntry = failed.find(f => (typeof f === 'string' ? f : f.reg_no) === reg);
            updateStudentItem(item, 'failed', failEntry && typeof failEntry === 'object' ? failEntry.error : null);
        } else if (reg === current) {
            updateStudentItem(item, 'current', null);
        }
    });
}

function onScrapingComplete(data) {
    resetScrapeBtn();
    if (data.results && data.results.length > 0) {
        document.getElementById('reportIframe').src = `${API_BASE}/report`;
        resultsSection.style.display = 'block';
        resultsSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
}

function resetScrapeBtn() {
    scrapeBtn.disabled = false;
    scrapeBtn.innerHTML = `
        <svg width="20" height="20" viewBox="0 0 20 20" fill="none">
            <path d="M4 10C4 6.68629 6.68629 4 10 4C13.3137 4 16 6.68629 16 10" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
            <path d="M16 10C16 13.3137 13.3137 16 10 16C6.68629 16 4 13.3137 4 10" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-dasharray="3 3"/>
            <circle cx="10" cy="10" r="2" fill="currentColor"/>
        </svg>
        Start Scraping`;
}


// ── Student List Helpers ─────────────────────────────────────────
function addStudentItem(reg, status) {
    const div = document.createElement('div');
    div.className = `student-item ${status}`;
    div.dataset.reg = reg;
    const icons = { pending: '○', current: '◉', success: '✓', failed: '✗' };
    div.innerHTML = `<span class="student-icon">${icons[status]}</span><span class="student-reg">${reg}</span><span class="student-error"></span>`;
    studentList.appendChild(div);
}

function updateStudentItem(item, status, errorMsg) {
    if (item.classList.contains(status) && !errorMsg) return;
    item.className = `student-item ${status}`;
    const icons = { pending: '○', current: '◉', success: '✓', failed: '✗' };
    item.querySelector('.student-icon').textContent = icons[status];
    const errorSpan = item.querySelector('.student-error');
    errorSpan.textContent = (errorMsg && status === 'failed') ? `— ${errorMsg}` : '';
}


// ── Results Table ────────────────────────────────────────────────



// ── Download ─────────────────────────────────────────────────────
downloadBtn.addEventListener('click', async () => {
    try {
        const res = await fetch(`${API_BASE}/download`);
        if (!res.ok) { const err = await res.json(); throw new Error(err.detail || 'Download failed'); }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a'); a.href = url; a.download = 'student_results.xlsx';
        document.body.appendChild(a); a.click(); document.body.removeChild(a);
        URL.revokeObjectURL(url);
    } catch (err) { showError(err.message); }
});

const downloadReportBtn = document.getElementById('downloadReportBtn');
if (downloadReportBtn) {
    downloadReportBtn.addEventListener('click', async () => {
        try {
            const res = await fetch(`${API_BASE}/report`);
            if (!res.ok) { const err = await res.json(); throw new Error(err.detail || 'Report download failed'); }
            const blob = await res.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a'); a.href = url; a.download = 'dashboard_report.html';
            document.body.appendChild(a); a.click(); document.body.removeChild(a);
            URL.revokeObjectURL(url);
        } catch (err) { showError(err.message); }
    });
}


// ── Error Toast ──────────────────────────────────────────────────
function showError(message) {
    const toast = document.createElement('div');
    toast.className = 'error-toast';
    toast.textContent = `⚠ ${message}`;
    document.body.appendChild(toast);
    toast.offsetHeight; // force reflow
    toast.classList.add('visible');
    setTimeout(() => { toast.classList.remove('visible'); setTimeout(() => document.body.removeChild(toast), 300); }, 5000);
}
}

// ── Markdown Formatter for AI Responses (GFM Tables, Code Blocks & XSS Sanitization) ──
function escapeHtml(str) {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function sanitizeRenderedHtml(html) {
    return String(html)
        .replace(/<\s*(script|iframe|object|embed|svg|style|form|meta|link)\b[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, '')
        .replace(/<\s*(script|iframe|object|embed|svg|style|form|meta|link)\b[^>]*\/?>/gi, '')
        .replace(/\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '')
        .replace(/(href|src)\s*=\s*(?:"\s*(?:javascript|vbscript|data\s*:\s*text\/html)[^"]*"|'\s*(?:javascript|vbscript|data\s*:\s*text\/html)[^']*')/gi, '$1="#"');
}

function formatInlineMarkdown(inlineStr) {
    if (!inlineStr) return '';
    // Preserve inline code spans before escaping/formatting
    const codeTokens = [];
    const withPlaceholders = String(inlineStr).replace(/`([^`]+)`/g, (_, code) => {
        const idx = codeTokens.length;
        codeTokens.push(`<code>${escapeHtml(code)}</code>`);
        return `\u0000CODE${idx}\u0000`;
    });

    let safe = escapeHtml(withPlaceholders)
        .replace(/\\\|/g, '|')
        .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/gi, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
        .replace(/\[([^\]]+)\]\((?:\s*(?:javascript|vbscript|data):[^)]*)\)/gi, '$1')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/__([^_]+)__/g, '<strong>$1</strong>')
        .replace(/(^|[^*])\*([^*]+)\*([^*]|$)/g, '$1<em>$2</em>$3')
        .replace(/(^|[^_])_([^_]+)_([^_]|$)/g, '$1<em>$2</em>$3');

    safe = safe.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || '');
    return safe;
}

function normalizeTableLine(line) {
    return String(line).replace(/\\\|/g, '|');
}

function isTableSeparatorLine(line) {
    const norm = normalizeTableLine(line).trim();
    return /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/.test(norm) || /^\|\s*:?-{2,}:?\s*\|$/.test(norm);
}

function parseTableCells(line) {
    let norm = normalizeTableLine(line).trim();
    if (norm.startsWith('|')) norm = norm.slice(1);
    if (norm.endsWith('|')) norm = norm.slice(0, -1);
    return norm.split('|').map(cell => cell.trim());
}

function parseTableAlignments(sepLine) {
    return parseTableCells(sepLine).map(cell => {
        const c = cell.trim();
        if (c.startsWith(':') && c.endsWith(':')) return 'center';
        if (c.endsWith(':')) return 'right';
        return 'left';
    });
}

function looksLikeTableRow(line) {
    const norm = normalizeTableLine(line).trim();
    return norm.includes('|') && parseTableCells(norm).length >= 2;
}

function formatMarkdown(text) {
    if (!text) return '';

    const rawLines = String(text).replace(/\r\n/g, '\n').split('\n');
    // Unfold inline-bundled bullet lists ONLY on non-table, non-code prose lines
    const lines = [];
    let scanInCode = false;
    for (let i = 0; i < rawLines.length; i++) {
        const cur = rawLines[i];
        if (cur.trim().startsWith('```')) {
            scanInCode = !scanInCode;
            lines.push(cur);
            continue;
        }
        if (scanInCode || looksLikeTableRow(cur) || isTableSeparatorLine(cur)) {
            lines.push(cur);
            continue;
        }
        const unfolded = cur
            .replace(/([.!?:\w\)])\s+([*•\-]\s+)/, '$1\n\n$2')
            .replace(/([.!?:\w\)])\s+([*•\-]\s+)/g, '$1\n$2')
            .replace(/([.!?:\w\)])\s+(\d+\.\s+)/g, '$1\n$2');
        unfolded.split('\n').forEach(sub => lines.push(sub));
    }

    let html = '';
    let inUl = false;
    let inOl = false;
    let inP = false;
    let inCode = false;
    let codeLang = '';
    let codeLines = [];

    const closeList = () => {
        if (inUl) { html += '</ul>'; inUl = false; }
        if (inOl) { html += '</ol>'; inOl = false; }
    };
    const closeP = () => {
        if (inP) { html += '</p>'; inP = false; }
    };
    const flushCode = () => {
        if (inCode) {
            const langAttr = codeLang ? ` class="language-${escapeHtml(codeLang)}"` : '';
            html += `<pre><code${langAttr}>${escapeHtml(codeLines.join('\n'))}</code></pre>`;
            inCode = false;
            codeLang = '';
            codeLines = [];
        }
    };

    for (let i = 0; i < lines.length; i++) {
        const rawLine = lines[i];
        const line = rawLine.trim();

        // Fenced code blocks
        if (line.startsWith('```')) {
            if (!inCode) {
                closeList();
                closeP();
                inCode = true;
                codeLang = line.slice(3).trim();
                codeLines = [];
            } else {
                flushCode();
            }
            continue;
        }
        if (inCode) {
            codeLines.push(rawLine);
            continue;
        }

        if (!line) {
            closeList();
            closeP();
            continue;
        }

        // GFM Table: header line followed by separator line
        if (i + 1 < lines.length && looksLikeTableRow(line) && isTableSeparatorLine(lines[i + 1])) {
            closeList();
            closeP();
            const headers = parseTableCells(line);
            const aligns = parseTableAlignments(lines[i + 1]);
            html += '<div class="chat-table-wrapper"><table class="chat-md-table"><thead><tr>';
            headers.forEach((h, idx) => {
                const align = aligns[idx] || 'left';
                html += `<th style="text-align:${align}">${formatInlineMarkdown(h)}</th>`;
            });
            html += '</tr></thead><tbody>';

            i += 2;
            while (i < lines.length) {
                const rowTrim = lines[i].trim();
                if (!rowTrim || !looksLikeTableRow(rowTrim) || isTableSeparatorLine(rowTrim)) {
                    i--;
                    break;
                }
                const cells = parseTableCells(rowTrim);
                html += '<tr>';
                for (let c = 0; c < headers.length; c++) {
                    const align = aligns[c] || 'left';
                    html += `<td style="text-align:${align}">${formatInlineMarkdown(cells[c] || '')}</td>`;
                }
                html += '</tr>';
                i++;
            }
            html += '</tbody></table></div>';
            continue;
        }

        // Headers
        const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
        if (hMatch) {
            closeList();
            closeP();
            const level = Math.min(hMatch[1].length + 1, 5);
            html += `<h${level}>${formatInlineMarkdown(hMatch[2])}</h${level}>`;
            continue;
        }

        // Horizontal rule
        if (/^([-*_])\1{2,}$/.test(line)) {
            closeList();
            closeP();
            html += '<hr>';
            continue;
        }

        // Blockquote
        if (line.startsWith('> ')) {
            closeList();
            closeP();
            html += `<blockquote>${formatInlineMarkdown(line.substring(2))}</blockquote>`;
            continue;
        }

        // Unordered list item (* or - or •)
        const ulMatch = line.match(/^([*•\-]|&bull;)\s+(.+)$/);
        if (ulMatch) {
            closeP();
            if (inOl) { html += '</ol>'; inOl = false; }
            if (!inUl) { html += '<ul>'; inUl = true; }
            html += `<li>${formatInlineMarkdown(ulMatch[2])}</li>`;
            continue;
        }

        // Ordered list item (1. item)
        const olMatch = line.match(/^(\d+)\.\s+(.+)$/);
        if (olMatch) {
            closeP();
            if (inUl) { html += '</ul>'; inUl = false; }
            if (!inOl) { html += '<ol>'; inOl = true; }
            html += `<li>${formatInlineMarkdown(olMatch[2])}</li>`;
            continue;
        }

        // Normal paragraph text
        closeList();
        if (!inP) {
            html += `<p>${formatInlineMarkdown(line)}`;
            inP = true;
        } else {
            html += `<br>${formatInlineMarkdown(line)}`;
        }
    }

    flushCode();
    closeList();
    closeP();
    return sanitizeRenderedHtml(html);
}

if (typeof window !== 'undefined' && typeof document !== 'undefined') {
// ── AI Chat Modal Logic ──────────────────────────────────────────
if (askAiBtn) {
    askAiBtn.addEventListener('click', () => {
        aiChatModal.style.display = 'flex';
        chatInput.focus();
    });
}
if (closeChatBtn) {
    closeChatBtn.addEventListener('click', () => {
        aiChatModal.style.display = 'none';
    });
}
if (chatForm) {
    chatForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const msg = chatInput.value.trim();
        if(!msg) return;
        
        // append user message
        const userDiv = document.createElement('div');
        userDiv.className = 'chat-message user-message';
        userDiv.textContent = msg;
        chatBody.appendChild(userDiv);
        chatInput.value = '';
        chatBody.scrollTop = chatBody.scrollHeight;
        
        // show typing...
        const typingDiv = document.createElement('div');
        typingDiv.className = 'chat-message ai-message';
        typingDiv.textContent = 'Thinking...';
        chatBody.appendChild(typingDiv);
        chatBody.scrollTop = chatBody.scrollHeight;
        
        try {
            const res = await fetch(`${API_BASE}/ask-ai`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({question: msg})
            });
            if(!res.ok) {
                const err = await res.json();
                throw new Error(err.detail || 'Failed to get answer');
            }
            const data = await res.json();
            typingDiv.innerHTML = formatMarkdown(data.answer);
        } catch (err) {
            typingDiv.textContent = `Error: ${err.message}`;
            typingDiv.style.color = '#f43f5e';
        }
        chatBody.scrollTop = chatBody.scrollHeight;
    });
}
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { formatMarkdown, sanitizeRenderedHtml };
}
