---
description: Gloss each line of a file or range in a few words each
argument-hint: <path>[:<line>|:<start>-<end>]  (blank = the file most recently discussed)
allowed-tools: Read, Grep, Glob, Bash(sed:*), Bash(wc:*)
---

Gloss the code at `$ARGUMENTS` line by line — a few words per line, not sentences.

If `$ARGUMENTS` is blank, use the file most recently read or discussed in this
conversation. Accepts `path`, `path:42`, or `path:42-80`; a bare line number
means that line plus ~10 either side, so the reader has context.

## Output

One line per source line, numbers left, gloss right, aligned. Nothing else — no
preamble, no summary paragraph after.

```
 412  value, or None when abstaining
 413  the fiscal years actually used
 414  set only when value is None
 415  input = operand missing, domain = undefined
```

Rules for the gloss:

- **A few words.** Six or so. No full sentences, no trailing periods.
- **Skip the obvious.** Blank lines, closing brackets, and bare `import x` get
  nothing — leave the gloss empty rather than writing "imports x". Docstring
  bodies get one gloss for the whole docstring, on its opening line.
- **Say what, not how.** `norm[k] = scale * item["value"]` is "scale to 원", not
  "multiply value by scale".
- **Name the domain term.** This is a Korean credit pipeline: write 부채비율,
  자본잠식, 감정평가액, ACODE, 주석 where they apply, rather than translating them.

## Then, only if there is something to say

After the block, add at most three bullets under `**Non-obvious:**` for lines
where the code looks wrong but is right — an abstention that must not be a zero,
a guard that exists for one specific failure, an ordering that matters. This
repo's comments already work that way (`AGENTS.md`, Conventions), so a line that
carries such a comment is a candidate; a line that *needs* one and lacks it is a
better one.

Say nothing if nothing qualifies. Do not pad to three.

## Do not

- Modify any file. This command reads.
- Re-explain what a `# comment` on the same line already says — gloss the code.
- Guess at a symbol defined elsewhere. Grep for it, or write `see <where>`.
