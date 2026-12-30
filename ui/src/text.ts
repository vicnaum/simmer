const esc = (s: unknown) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!,
  )
/* ---------------- markdown (escaped first: transcript text is untrusted) ---------------- */
const extLink = (u: string, t: string) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`
// File extensions that are never web domains. Real TLDs that double as extensions (.ai, .app, .so, .io) stay out.
const fileSuffix =
  /^(?:html?|md|markdown|txt|jsonl?|ya?ml|toml|xml|csv|tsv|pdf|png|jpe?g|gif|webp|svg|zip|gz|log|ini|cfg|conf|py|rs|sh|bash|zsh|js|jsx|tsx?|css|scss|java|cpp|hpp|sql|lock|dmg|exe|msi|pkg|ipa|apk|iso|tar|tgz|bz2|xz|7z|rar|mp3|mp4|mov|m4a|wav|aac|flac|ogg|opus|heic|tiff?|bmp|ico|icns|psd|docx?|xlsx?|pptx?|rtf|epub|fb2|mobi|bin|dll|dylib|swift|go|rb|php|kt|dart|vue|lua|ipynb|sqlite3?|db|wasm|ttf|otf|woff2?|plist|patch|diff|bak|tmp|jsonc)$/i
function webUrl(token: string) {
  if (/^https?:\/\/./i.test(token)) return token
  if (/^[A-Z][\w-]*\.app$/.test(token)) return null
  const host = token.match(
    /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24})(?::\d{1,5})?(?=[/?#]|$)/i,
  )
  return host && !fileSuffix.test(host[1]) ? `https://${token}` : null
}
/** "ann@example.com", also with mailto: in front. Not "icon@2x.png". */
function mailAddress(token: string) {
  const [, address, tld] = token.match(/^(?:mailto:)?([\w.+-]+@(?:[a-z0-9-]+\.)+([a-z]{2,24}))$/i) || []
  return address && !fileSuffix.test(tld) ? address : null
}
// Not a link: "Copy Link" would copy mailto: with it. A click copies the address, and so does a right-click's Copy.
const mailCopy = (address: string, label = address) =>
  `<span class="mail" role="button" tabindex="0" data-mail="${address}" data-tip="Click to copy ${address}">${label}</span>`
const filePathSegment = /(?:^|\/)[^/.][^/]*\.(?!\d+(?:\/|$))[a-z0-9]{1,12}(?=\/|$)/i
const looksPath = (p: string) =>
  !!p &&
  !/^\/[\w-]+$/.test(p) &&
  !/^[A-Z][\w-]*\.app$/.test(p) &&
  !/^v?\d+(?:\.\d+)+$/i.test(p) &&
  !/\s|[*?\[\]]/.test(p) &&
  !/^[a-z][a-z0-9+.-]*:\/\//i.test(p) &&
  (p.includes('/') || filePathSegment.test(p))
/** Link targets are URL-encoded ("Logic%20Pro.app", already escaped for HTML): decode, then escape again. */
function decoded(u: string) {
  if (!/%[0-9a-f]{2}/i.test(u)) return u
  try {
    return esc(decodeURIComponent(u.replace(/&amp;/g, '&')))
  } catch {
    return u
  }
}
/** "file:///Users/me/a%20b.html#top" -> the path on this Mac. Other hosts are not files here. */
function fileUrl(token: string) {
  const path = token.match(/^file:\/\/(?:localhost)?(\/[^?#]+)/i)?.[1]
  return path && !/[\s*\[\]]/.test(path) ? decoded(path) : null
}
// A bare prose filename needs a letter in its stem and a letter at the start of its extension.
// "e.g." loses its final period during tokenization, so exclude the resulting abbreviation here.
const proseFilename = /\p{L}[^/]*\.[a-z][a-z0-9]{0,11}$/iu
const looksProsePath = (p: string) =>
  looksPath(p) &&
  (p.includes('/')
    ? /^(?:\/|~\/|\.\.?\/)/.test(p) || p.endsWith('/') || filePathSegment.test(p)
    : proseFilename.test(p) && !/^e\.g$/i.test(p))
function pathLink(p: string, label = p, base = '') {
  const link = (target: string, text: string, directory: boolean) =>
    `<a href="#" draggable="false" class="fpath" data-path="${target}"${base ? ` data-base="${encodeURIComponent(base)}"` : ''}${directory ? ' data-directory="true"' : ''} data-tip="${directory ? 'Open folder in Finder' : 'Open'}">${text}</a>`
  if (label !== p || !p.includes('/')) return link(p, label, p.endsWith('/'))
  const parts = p.split('/')
  let prefix = ''
  const segments = parts.map((part, i) => {
    prefix += (i ? '/' : '') + part
    return part ? link(prefix, part, i < parts.length - 1) : ''
  })
  return `<span class="path-segments">${segments.join('/')}</span>`
}
function linkify(s: string, base: string, keep: (markup: string) => string) {
  // Markdown links first, then bare http(s) URLs. A relative Markdown link in a file preview keeps that
  // file's folder as its base; ordinary transcript paths resolve from the session cwd on click.
  s = s.replace(/\[([^\]]+)\]\(([^\s)]*)\)/g, (m, t, u) => {
    const url = webUrl(u)
    if (url) return keep(extLink(url, t))
    const mail = mailAddress(u)
    if (mail) return keep(mailCopy(mail, t))
    // Codex cites with empty or pseudo targets ("[0](ctx)", "[0]()"): show the label, not a broken link.
    if (!u || u === 'ctx') return t
    const file = fileUrl(u)
    if (file) return keep(pathLink(file, t, base))
    // Codex links files with a line suffix: "plan.md:25", "app.py:12:3", "file.md#L25". Open the file itself.
    u = u.replace(/(?:#L\d+(?:-L?\d+)?|:\d+(?::\d+)?)$/, '')
    if (!looksPath(u)) return m
    return keep(pathLink(decoded(u), t, base))
  })
  return linkUrls(s, keep)
}
function linkUrls(s: string, keep: (markup: string) => string) {
  return s.replace(/(^|[^"'>=\w\/])(https?:\/\/(?:(?!&(?:quot|lt|gt);)[^\s<])+)/gi, (m, pre, u) => {
    const tail = (u.match(/[).,;:!?\]*]+$/) || [''])[0],
      url = tail ? u.slice(0, -tail.length) : u
    return url.length > 8 ? `${pre}${keep(extLink(url, url))}${tail}` : m
  })
}
function linkTokens(s: string, base: string, keep: (markup: string) => string) {
  return s
    .split(/(<[^>]+>)/g)
    .map((part, i) =>
      i % 2
        ? part
        : part.replace(/(^|[\s(«]|&quot;|&#39;)([^\s<>()`«»]+)/g, (m, pre, token) => {
            const tail = (token.match(/(?:[.,;:!?)]+|&quot;|&#39;)+$/) || [''])[0]
            const path = tail ? token.slice(0, -tail.length) : token
            if (path.includes('\u0000')) return m
            const [, open, inner, close] = path.match(/^((?:&lt;)?)(.*?)((?:&gt;?)?)$/)!
            const mail = mailAddress(inner)
            if (mail) return `${pre}${open}${keep(mailCopy(mail, inner))}${close}${tail}`
            const url = webUrl(path)
            const file = fileUrl(path)
            const link = url
              ? extLink(url, path)
              : file
                ? pathLink(file, path, base)
                : looksProsePath(path)
                  ? pathLink(path, path, base)
                  : null
            return link ? `${pre}${keep(link)}${tail}` : m
          }),
    )
    .join('')
}
function inline(s: string, base = '') {
  // Keep markup out of subsequent inline passes so a path or URL label never becomes a nested link.
  const snippets: string[] = []
  const keep = (html: string) => `\u0000${snippets.push(html) - 1}\u0000`
  const text = s.replace(/`([^`]+)`/g, (m, c) => {
    // "! command": something for the user to run. Links.tsx runs it; the style shows the button only in answers and cards.
    const command = c.match(/^!\s+([^\s!=].*)$/)?.[1]
    if (command)
      return keep(
        `<code>${c}</code><button type="button" class="run-command" data-run="${command}" data-tip="Run it in a new terminal window, in this session's folder. If it deletes something, it waits there for your Enter">Run in terminal</button>`,
      )
    const url = /\s/.test(c) ? null : webUrl(c)
    // A whole code span that starts with / or ~/ is one path even with spaces ("~/Library/Application Support/…"),
    // unless it looks like a command (flags, pipes, variables).
    const spacedPath =
      /^(?:~\/|\/)[^\n*?\[\]<>|;&$`"']+$/.test(c) && /\s/.test(c) && !/\s-{1,2}[A-Za-z]/.test(c)
    return keep(
      `<code>${mailAddress(c) ? mailCopy(mailAddress(c)!, c) : url ? extLink(url, c) : fileUrl(c) ? pathLink(fileUrl(c)!, c, base) : looksPath(c) || spacedPath ? pathLink(c, c, base) : c}</code>`,
    )
  })
  const styled = linkify(text, base, keep)
    .replace(/\*\*([^*]+?)\*\*/g, '<b>$1</b>')
    .replace(/(^|[\s(])\*([^*\s][^*]*)\*(?=[\s).,;:!?]|$)/g, '$1<i>$2</i>')
  return linkTokens(styled, base, keep).replace(/\u0000(\d+)\u0000/g, (m, i) => snippets[+i] ?? m)
}
const quoteBlock = (html: string) =>
  `<div class="quoteblock"><button type="button" class="copy-code" data-tip="Copy quote">Copy</button><blockquote>${html || '<br>'}</blockquote></div>`
/** A message with answers to questions (see questions.ts, compose): what was typed itself, then the answers. */
export function answerParts(text: string) {
  const heads = [...text.matchAll(/(?:^|\n\n)(Answer to|Not needed:|Done:|Won't do:|About your report|Challenged your decision) "([^"\n]*)" \(([\w.:-]+)\)(?:: )?/g)]
  return {
    own: heads.length ? text.slice(0, heads[0].index) : text,
    answers: heads.map((m, i) => ({
      id: m[3],
      question: m[2],
      verb: m[1],
      answer: text.slice(m.index! + m[0].length, heads[i + 1]?.index).trim(),
    })),
  }
}
/** The agent gets the plain text. The page shows each question small, with the answer under it. */
export function renderPromptText(text: string, asked?: { kind?: string; id: string; question: string }[] | null) {
  const { own, answers } = answerParts(text)
  if (!answers.length) return renderTyped(text)
  return (
    (own.trim() ? renderTyped(own.trim()) : '') +
    `<div class="answers${own.trim() ? ' after' : ''}">` +
    answers
      .map(({ id, question, answer, verb }) => {
        const challenge = verb === 'Challenged your decision'
        const report = verb === 'About your report'
        const kind = report ? 'report' : challenge ? 'decision' : verb === 'Answer to' ? 'ask' : 'todo'
        const label = report ? 'Reply' : challenge ? 'Challenged' : verb === 'Answer to' ? '' : verb.slice(0, -1)
        // The message carries a shortened question. The whole one is known while it is on the session's list.
        const matches = asked?.filter((a) => a.id === id && (verb === 'Not needed:' ? a.kind !== 'decision' && a.kind !== 'report' : (a.kind || 'ask') === kind))
          .map((a) => a.question.replace(/[*`]/g, '').replace(/\s+/g, ' ').trim())
          .filter((whole) => whole.replace(/"/g, "'").startsWith(question.replace(/…$/, '')))
        return `<div><span>${esc(matches?.length === 1 ? matches[0] : question)}</span>${
          !answer && label ? `<i>${esc(label)}</i>` : `<b>${label ? esc(label) + ': ' : ''}${renderTyped(answer)}</b>`
        }</div>`
      })
      .join('') +
    '</div>'
  )
}
function renderTyped(text: string) {
  // Only links and quotes are rendered. The rest of the user's message stays literal, including its spacing.
  const snippets: string[] = []
  const keep = (html: string) => `\u0000${snippets.push(html) - 1}\u0000`
  let linked = esc(text).replace(/\u0000/g, '')
  // A dropped file whose path has spaces arrives quoted.
  linked = linked.replace(/(&quot;|&#39;)((?:~\/|\/)(?:(?!&quot;|&#39;)[^\n<>])+)\1/g, (m, q, path) =>
    /^\/[\w-]+$/.test(path) ? m : q + keep(pathLink(path)) + q,
  )
  linked = linkTokens(linkUrls(linked, keep), '', keep).replace(
    /\u0000(\d+)\u0000/g,
    (m, i) => snippets[+i] ?? m,
  )
  return linked.replace(/^(?:&gt;(?: [^\n]*)?(?:\n|$))+/gm, (block) => {
    const lines = block
      .replace(/\n$/, '')
      .split('\n')
      .map((line) => line.replace(/^&gt; ?/, ''))
    if (lines.at(-1) === '') lines.push('')
    return quoteBlock(lines.join('<br>'))
  })
}
const listMarker = /^([ \t]*)(?:[-*]|(\d+)\.)[ \t]+(.*)$/
function listIndent(spaces: string) {
  let column = 0
  for (const space of spaces) column += space === '\t' ? 4 - (column % 4) : 1
  return column
}
/** The paths of a SendUserFile call. Agents sometimes write the list as text, also inside a list: '["/a.html"]'. */
export function sentPaths(files: unknown): string[] {
  if (Array.isArray(files)) return files.flatMap(sentPaths)
  if (typeof files !== 'string' || !files.trim()) return []
  if (/^\s*\[\s*"/.test(files))
    try {
      return sentPaths(JSON.parse(files))
    } catch {
      // a file whose name really looks like that
    }
  return [files]
}
export function md(src: string, base = '') {
  const lines = esc(src).split(/\r?\n/)
  const out = []
  let i = 0
  const renderList = (first: RegExpMatchArray): string => {
    const indent = listIndent(first[1]),
      number = first[2],
      ordered = Boolean(number)
    const tag = ordered ? 'ol' : 'ul'
    const start = ordered && number !== '1' ? ` start="${number}"` : ''
    const items = []
    for (
      let marker: RegExpMatchArray | null = first;
      marker && listIndent(marker[1]) === indent && Boolean(marker[2]) === ordered;
      marker = lines[i]?.match(listMarker)
    ) {
      let text = marker[3],
        body = ''
      i++
      while (i < lines.length) {
        const line = lines[i],
          child = line.match(listMarker)
        if (child) {
          if (listIndent(child[1]) <= indent) break
          body += inline(text, base) + renderList(child)
          text = ''
        } else if (!line.trim()) {
          let next = i + 1
          while (next < lines.length && !lines[next].trim()) next++
          const following = lines[next]?.match(listMarker)
          if (!following || listIndent(following[1]) <= indent) break
          i = next
        } else {
          if (listIndent(line.match(/^[ \t]*/)![0]) < indent + 2) break
          text += (text ? ' ' : '') + line.trim()
          i++
        }
      }
      items.push(`<li>${body}${inline(text, base)}</li>`)
    }
    return `<${tag}${start}>${items.join('')}</${tag}>`
  }
  while (i < lines.length) {
    const l = lines[i]
    if (/^```/.test(l)) {
      const buf = []
      i++
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++])
      i++
      out.push(
        `<div class="codeblock"><button type="button" class="copy-code" data-tip="Copy code">Copy</button><pre><code>${buf.join('\n')}</code></pre></div>`,
      )
      continue
    }
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
      // short cells (numbers, sizes, dates) never wrap; longer ones wrap at spaces
      const cells = (r: string) =>
        r
          .trim()
          .replace(/^\||\|$/g, '')
          .split('|')
          .map((c) => ({ html: inline(c.trim(), base), nw: c.trim().replace(/[*`]/g, '').length <= 14 }))
      const cell = (tag: string, c: ReturnType<typeof cells>[number]) =>
        `<${tag}${c.nw ? ' class="nw"' : ''}>${c.html}</${tag}>`
      const head = cells(l)
      i += 2
      const body = []
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) body.push(cells(lines[i++]))
      out.push(
        `<table><tr>${head.map((c) => cell('th', c)).join('')}</tr>${body.map((r) => `<tr>${r.map((c) => cell('td', c)).join('')}</tr>`).join('')}</table>`,
      )
      continue
    }
    let m
    if ((m = l.match(/^(#{1,4})\s+(.*)/))) {
      out.push(`<h${m[1].length + 1}>${inline(m[2], base)}</h${m[1].length + 1}>`)
      i++
      continue
    }
    if ((m = l.match(listMarker))) {
      out.push(renderList(m))
      continue
    }
    if (/^&gt;\s?/.test(l)) {
      const buf = []
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) buf.push(lines[i++].replace(/^&gt;\s?/, ''))
      out.push(quoteBlock(inline(buf.join('<br>'), base)))
      continue
    }
    if (!l.trim()) {
      i++
      continue
    }
    const buf = [l]
    i++
    while (
      i < lines.length &&
      lines[i].trim() &&
      !listMarker.test(lines[i]) &&
      !/^(```|#{1,4}\s|&gt;|\s*\|)/.test(lines[i])
    )
      buf.push(lines[i++])
    out.push(`<p>${inline(buf.join('<br>'), base)}</p>`)
  }
  return out.join('')
}

/** Text for files dropped into a message: one stays in the line, several get a line each. */
export function droppedPaths(before: string, paths: string[], after: string) {
  if (paths.length < 2) return (/\S$/.test(before) ? ' ' : '') + paths.join('') + (/^\S/.test(after) ? ' ' : '')
  const open = before && !before.endsWith('\n') ? '\n' : ''
  return open + paths.join('\n') + (after.startsWith('\n') ? '' : '\n')
}
