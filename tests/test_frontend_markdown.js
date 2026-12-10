/**
 * test_frontend_markdown.js — Automated unit tests for GFM Markdown, table rendering,
 * escaped pipe handling, XSS sanitization, and responsive CSS wrappers in frontend/app.js.
 */

const assert = require('assert');
const fs = require('fs');
const path = require('path');

const { formatMarkdown } = require(path.join(__dirname, '..', 'frontend', 'app.js'));
const styleCss = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'style.css'), 'utf8');

console.log('=== Frontend Markdown & XSS Regression Tests ===');

// 1. Standard GFM Table rendering inside responsive wrapper
const stdTable = [
    '### Verified Gender Performance Comparison:',
    '',
    '| Metric | Male Students | Female Students |',
    '| :--- | :---: | ---: |',
    '| **Pass Percentage** | **50.0%** | **66.67%** |',
    '| **Average Total** | 174.25 | 189.33 |',
].join('\n');

const htmlStd = formatMarkdown(stdTable);
assert(htmlStd.includes('<div class="chat-table-wrapper"><table class="chat-md-table">'), 'Missing responsive table wrapper');
assert(htmlStd.includes('<thead><tr><th style="text-align:left">Metric</th><th style="text-align:center">Male Students</th><th style="text-align:right">Female Students</th></tr></thead>'), 'Table headers/alignment mismatch');
assert(htmlStd.includes('<td style="text-align:left"><strong>Pass Percentage</strong></td>'), 'Bold inline formatting inside table failed');
assert(htmlStd.includes('<td style="text-align:right">189.33</td>'), 'Cell alignment failed');
console.log('1. Standard GFM table rendering & alignment: PASS');

// 2. Escaped pipe table handling (\| Metric | ... |)
const escapedTable = [
    '\\| Metric | Male Students | Female Students |',
    '\\| :--- | :--- | :--- |',
    '\\| Enrolled | 5 | 3 |',
].join('\n');

const htmlEscaped = formatMarkdown(escapedTable);
assert(!htmlEscaped.includes('\\|'), 'Escaped pipes leaked into DOM output');
assert(htmlEscaped.includes('<table class="chat-md-table">'), 'Escaped pipe table failed to render as <table>');
assert(htmlEscaped.includes('<td style="text-align:left">5</td>'), 'Escaped pipe cell data missing');
console.log('2. Escaped pipe table normalization: PASS');

// 3. Multi-line paragraphs, headings, lists, and code blocks
const multiDoc = [
    '## Summary Heading',
    '',
    'First paragraph line one.',
    'First paragraph line two.',
    '',
    '* Bullet **alpha**',
    '* Bullet `beta`',
    '',
    '1. First item',
    '2. Second item',
    '',
    '```python',
    'print("<b>safe</b>")',
    '```',
].join('\n');

const htmlMulti = formatMarkdown(multiDoc);
assert(htmlMulti.includes('<h3>Summary Heading</h3>'), 'Heading failed');
assert(htmlMulti.includes('<p>First paragraph line one.<br>First paragraph line two.</p>'), 'Multiline paragraph failed');
assert(htmlMulti.includes('<ul><li>Bullet <strong>alpha</strong></li><li>Bullet <code>beta</code></li></ul>'), 'Unordered list failed');
assert(htmlMulti.includes('<ol><li>First item</li><li>Second item</li></ol>'), 'Ordered list failed');
assert(htmlMulti.includes('<pre><code class="language-python">print(&quot;&lt;b&gt;safe&lt;/b&gt;&quot;)</code></pre>'), 'Code block failed');
console.log('3. Headings, multiline prose, lists & fenced code blocks: PASS');

// 4. XSS sanitization
const xssInput = [
    'Hello <script>alert("xss")</script>',
    '<img src=x onerror=alert(1)>',
    '[click](javascript:alert(2))',
    '**Safe Bold**',
].join('\n');

const htmlXss = formatMarkdown(xssInput);
assert(!htmlXss.toLowerCase().includes('<script'), 'Script tag was not neutralized/escaped');
assert(!htmlXss.toLowerCase().includes('onerror='), 'Event handler attribute not neutralized/escaped');
assert(!htmlXss.toLowerCase().includes('javascript:'), 'javascript: URI was allowed');
assert(htmlXss.includes('<strong>Safe Bold</strong>'), 'Safe Markdown stripped');
console.log('4. XSS sanitization: PASS');

// 5. Responsive CSS rules present in style.css
assert(styleCss.includes('.chat-table-wrapper'), 'Missing .chat-table-wrapper in style.css');
assert(styleCss.includes('overflow-x: auto'), 'Missing horizontal scroll on .chat-table-wrapper');
assert(styleCss.includes('@media (max-width: 640px)') && styleCss.includes('.chat-modal'), 'Missing mobile responsive chat rule');
console.log('5. Responsive table & mobile CSS rules: PASS');

console.log('\nALL FRONTEND TESTS COMPLETED SUCCESSFULLY!');
