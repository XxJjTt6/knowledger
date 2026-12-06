// 把参赛文档的 Markdown（受限子集）转成 Word。
// 用法：node md2docx.js <input.md> <output.docx>
// 支持：# ## ### 标题、段落、- 列表、1. 列表、表格、> 引用、```代码块、![说明](图片路径)、**粗体**、`代码`、分页符 <!-- pagebreak -->
const fs = require("fs");
const path = require("path");
const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, Table, TableRow, TableCell, WidthType, ShadingType,
  AlignmentType, ImageRun, PageBreak, ExternalHyperlink, LevelFormat, BorderStyle, TableOfContents, Footer, PageNumber, TabStopType,
} = require("docx");

const [, , input, output] = process.argv;
const baseDir = path.dirname(path.resolve(input));
const lines = fs.readFileSync(input, "utf8").replace(/\r/g, "").split("\n");

const FONT = "Microsoft YaHei";
const MONO = "Consolas";
const PAGE_W = 11906, MARGIN = 1247;           // A4，左右 2.2 cm
const CONTENT_W = PAGE_W - 2 * MARGIN;
const INK = "1F2328", MUTED = "6B7280", ACCENT = "2F5FA7", HEAD_FILL = "EEF2F7", BORDER = "C9D1DB";

function runs(text, opts = {}) {
  // **粗体**、`代码` 与 https:// 链接（可点击）
  const out = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|https?:\/\/[A-Za-z0-9._\/\-]+)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(new TextRun({ text: text.slice(last, m.index), font: FONT, ...opts }));
    const t = m[0];
    if (t.startsWith("http")) out.push(new ExternalHyperlink({ link: t, children: [new TextRun({ text: t, font: FONT, ...opts, color: "1F5FBF", underline: {} })] }));
    else if (t.startsWith("**")) out.push(new TextRun({ text: t.slice(2, -2), bold: true, font: FONT, ...opts }));
    else out.push(new TextRun({ text: t.slice(1, -1), font: MONO, size: (opts.size || 21) - 2, color: "8A3B12", ...opts, bold: false }));
    last = m.index + t.length;
  }
  if (last < text.length) out.push(new TextRun({ text: text.slice(last), font: FONT, ...opts }));
  return out;
}

function pngSize(buf) { return { w: buf.readUInt32BE(16), h: buf.readUInt32BE(20) }; }
function jpgSize(buf) {
  let i = 2;
  while (i < buf.length) {
    const marker = buf[i + 1], len = buf.readUInt16BE(i + 2);
    if (marker >= 0xc0 && marker <= 0xc3) return { h: buf.readUInt16BE(i + 5), w: buf.readUInt16BE(i + 7) };
    i += 2 + len;
  }
  return { w: 800, h: 600 };
}

function image(src, caption) {
  const p = path.resolve(baseDir, src);
  const buf = fs.readFileSync(p);
  const type = p.toLowerCase().endsWith(".png") ? "png" : "jpg";
  const { w, h } = type === "png" ? pngSize(buf) : jpgSize(buf);
  const maxW = 600, maxH = 760;                 // 像素（docx 按 96 dpi 换算）
  let width = maxW, height = Math.round((h * maxW) / w);
  if (height > maxH) { height = maxH; width = Math.round((w * maxH) / h); }
  const out = [new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 120, after: 60 },
    children: [new ImageRun({ type, data: buf, transformation: { width, height } })] })];
  if (caption) out.push(new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 200 },
    children: runs(caption, { size: 18, color: MUTED }) }));
  return out;
}

function table(rows) {
  const cells = rows.map((r) => r.replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
  const header = cells[0];
  const body = cells.slice(2);
  const n = header.length;
  // 列宽按各列最长文字估算，中文按 2 个单位
  const len = (s) => [...s.replace(/\*\*|`/g, "")].reduce((a, ch) => a + (ch.charCodeAt(0) > 255 ? 2 : 1), 0);
  const weights = header.map((_, j) => Math.min(60, Math.max(9, ...[header, ...body].map((r) => len(r[j] || "")))));
  const total = weights.reduce((a, b) => a + b, 0);
  const widths = weights.map((w) => Math.floor((w / total) * CONTENT_W));
  widths[n - 1] += CONTENT_W - widths.reduce((a, b) => a + b, 0);
  const border = { style: BorderStyle.SINGLE, size: 4, color: BORDER };
  const mk = (text, j, isHead) => new TableCell({
    width: { size: widths[j], type: WidthType.DXA },
    shading: isHead ? { fill: HEAD_FILL, type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 50, bottom: 50, left: 90, right: 90 },
    borders: { top: border, bottom: border, left: border, right: border },
    children: (text || "").split("<br>").map((t) => new Paragraph({ spacing: { before: 0, after: 0, line: 276 },
      children: runs(t, { size: 18, bold: isHead || undefined, color: INK }) })),
  });
  return new Table({
    width: { size: CONTENT_W, type: WidthType.DXA }, columnWidths: widths,
    rows: [new TableRow({ tableHeader: true, children: header.map((t, j) => mk(t, j, true)) }),
      ...body.map((r) => new TableRow({ cantSplit: true, children: header.map((_, j) => mk(r[j], j, false)) }))],
  });
}

const children = [];
let i = 0, para = [];
const flush = () => {
  if (para.length) children.push(new Paragraph({ spacing: { after: 120, line: 360 }, children: runs(para.join("")) }));
  para = [];
};
const spacer = () => children.push(new Paragraph({ spacing: { after: 60 }, children: [] }));

while (i < lines.length) {
  const l = lines[i];
  if (l.startsWith("<!-- pagebreak -->")) { flush(); children.push(new Paragraph({ children: [new PageBreak()] })); i++; continue; }
  if (l.startsWith("<!-- toc -->")) {
    flush();
    children.push(new Paragraph({ spacing: { after: 200 }, children: [new TextRun({ text: "目录", bold: true, size: 32, font: FONT, color: INK })] }));
    children.push(new TableOfContents("目录", { hyperlink: true, headingStyleRange: "1-2" }));
    i++; continue;
  }
  if (l.startsWith("<!--")) { i++; continue; }
  const h = l.match(/^(#{1,3}) (.*)/);
  if (h) {
    flush();
    const level = h[1].length;
    if (level === 1 && i === 0) {
      children.push(new Paragraph({ spacing: { before: 2400, after: 300 }, alignment: AlignmentType.LEFT,
        children: [new TextRun({ text: h[2], bold: true, size: 48, font: FONT, color: INK })] }));
    } else {
      children.push(new Paragraph({ heading: [HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3][level - 1],
        children: [new TextRun({ text: h[2], font: FONT })] }));
    }
    i++; continue;
  }
  if (l.startsWith("```")) {
    flush();
    i++;
    const code = [];
    while (i < lines.length && !lines[i].startsWith("```")) code.push(lines[i++]);
    i++;
    code.forEach((c, k) => children.push(new Paragraph({
      shading: { fill: "F6F8FA", type: ShadingType.CLEAR, color: "auto" },
      spacing: { before: k === 0 ? 80 : 0, after: k === code.length - 1 ? 160 : 0, line: 260 },
      indent: { left: 200, right: 200 },
      children: [new TextRun({ text: c || " ", font: MONO, size: 17, color: INK })] })));
    continue;
  }
  if (l.startsWith("|")) {
    flush();
    const rows = [];
    while (i < lines.length && lines[i].startsWith("|")) rows.push(lines[i++]);
    children.push(table(rows));
    spacer();
    continue;
  }
  const img = l.match(/^!\[(.*?)\]\((.*?)\)/);
  if (img) { flush(); children.push(...image(img[2], img[1])); i++; continue; }
  if (l.startsWith("> ")) {
    flush();
    const q = [];
    while (i < lines.length && lines[i].startsWith(">")) q.push(lines[i++].replace(/^>\s?/, ""));
    q.filter((t) => t.trim()).forEach((t, k, arr) => children.push(new Paragraph({
      shading: { fill: "F3F6FB", type: ShadingType.CLEAR, color: "auto" },
      border: { left: { style: BorderStyle.SINGLE, size: 18, color: ACCENT, space: 8 } },
      indent: { left: 240 }, spacing: { before: k === 0 ? 120 : 0, after: k === arr.length - 1 ? 160 : 40, line: 340 },
      children: runs(t.replace(/^- /, "· "), { size: 20, color: INK }) })));
    continue;
  }
  const b = l.match(/^(\s*)- (.*)/);
  if (b) {
    flush();
    children.push(new Paragraph({ numbering: { reference: "bullets", level: b[1].length >= 2 ? 1 : 0 },
      spacing: { after: 60, line: 340 }, children: runs(b[2]) }));
    i++; continue;
  }
  const nm = l.match(/^(\d+)\. (.*)/);
  if (nm) {
    flush();
    children.push(new Paragraph({ numbering: { reference: "numbers", level: 0, instance: children.length }, spacing: { after: 60, line: 340 },
      children: runs(nm[2]) }));
    // 连续的编号列表共用同一个 instance
    let inst = children.length;
    i++;
    while (i < lines.length && /^\d+\. /.test(lines[i])) {
      const t = lines[i].replace(/^\d+\. /, "");
      children.push(new Paragraph({ numbering: { reference: "numbers", level: 0, instance: inst - 1 }, spacing: { after: 60, line: 340 }, children: runs(t) }));
      i++;
    }
    continue;
  }
  if (!l.trim() || l.trim() === "---") { flush(); i++; continue; }
  para.push(l.trim());
  i++;
}
flush();

const doc = new Document({
  creator: "驭知 Rein", title: "驭知 Rein · 参赛文档",
  styles: {
    default: { document: { run: { font: FONT, size: 21, color: INK } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: INK }, paragraph: { spacing: { before: 360, after: 160 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 26, bold: true, color: ACCENT }, paragraph: { spacing: { before: 280, after: 120 }, keepNext: true, outlineLevel: 1 } },
      { id: "Heading3", name: "Heading 3", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 22, bold: true, color: INK }, paragraph: { spacing: { before: 200, after: 80 }, keepNext: true, outlineLevel: 2 } },
    ],
  },
  numbering: { config: [
    { reference: "bullets", levels: [
      { level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 420, hanging: 280 } } } },
      { level: 1, format: LevelFormat.BULLET, text: "◦", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 840, hanging: 280 } } } }] },
    { reference: "numbers", levels: [
      { level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 420, hanging: 320 } } } }] },
  ] },
  sections: [{
    properties: { page: { size: { width: PAGE_W, height: 16838 }, margin: { top: 1300, bottom: 1300, left: MARGIN, right: MARGIN } } },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
      children: [new TextRun({ children: ["— ", PageNumber.CURRENT, " —"], size: 16, color: MUTED, font: FONT })] })] }) },
    children,
  }],
});

Packer.toBuffer(doc).then((buf) => { fs.writeFileSync(output, buf); console.log("written", output); });
