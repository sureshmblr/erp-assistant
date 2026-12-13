// Minimal, safe Markdown renderer for assistant replies.
// Escapes all HTML first, then supports: headings, bold/italic, inline code, code blocks,
// bullet/numbered lists, tables and http(s) links.
(function () {
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function inline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
    s = s.replace(/(^|\W)_([^_\s][^_]*)_(?=\W|$)/g, "$1<em>$2</em>");
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, function (_, text, url) {
      return '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + text + "</a>";
    });
    return s;
  }

  function isTableSep(line) { return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line); }
  function cells(line) {
    line = line.trim().replace(/^\|/, "").replace(/\|$/, "");
    return line.split("|").map(function (c) { return c.trim(); });
  }
  function numeric(s) { return /^[-+]?[\d,]+(\.\d+)?%?$/.test(s.replace(/^[A-Z$]{1,3}\s?/, "")); }

  function render(md) {
    var lines = (md || "").replace(/\r/g, "").split("\n");
    var out = [], i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (/^```/.test(line)) {
        var code = []; i++;
        while (i < lines.length && !/^```/.test(lines[i])) { code.push(lines[i]); i++; }
        i++; out.push("<pre><code>" + esc(code.join("\n")) + "</code></pre>"); continue;
      }
      if (/^\s*\|/.test(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        var head = cells(line); i += 2;
        var html = '<div class="table-wrap"><table><thead><tr>' +
          head.map(function (h) { return "<th>" + inline(h) + "</th>"; }).join("") + "</tr></thead><tbody>";
        while (i < lines.length && /^\s*\|/.test(lines[i])) {
          html += "<tr>" + cells(lines[i]).map(function (c) {
            return '<td' + (numeric(c) ? ' class="num"' : "") + ">" + inline(c) + "</td>";
          }).join("") + "</tr>";
          i++;
        }
        out.push(html + "</tbody></table></div>"); continue;
      }
      var h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) { var lvl = Math.min(h[1].length + 2, 6); out.push("<h" + lvl + ">" + inline(h[2]) + "</h" + lvl + ">"); i++; continue; }
      if (/^\s*([-*•]|\d+\.)\s+/.test(line)) {
        var ordered = /^\s*\d+\./.test(line), items = [];
        while (i < lines.length && /^\s*([-*•]|\d+\.)\s+/.test(lines[i])) {
          items.push("<li>" + inline(lines[i].replace(/^\s*([-*•]|\d+\.)\s+/, "")) + "</li>"); i++;
        }
        out.push((ordered ? "<ol>" : "<ul>") + items.join("") + (ordered ? "</ol>" : "</ul>")); continue;
      }
      if (!line.trim()) { i++; continue; }
      var para = [];
      while (i < lines.length && lines[i].trim() && !/^(```|#{1,4}\s|\s*\||\s*([-*•]|\d+\.)\s)/.test(lines[i])) {
        para.push(inline(lines[i])); i++;
      }
      if (para.length) out.push("<p>" + para.join("<br>") + "</p>");
      else { out.push("<p>" + inline(line) + "</p>"); i++; }
    }
    return out.join("\n");
  }

  window.renderMarkdown = render;
})();
