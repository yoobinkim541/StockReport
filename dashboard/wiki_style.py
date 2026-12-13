"""Styles scoped to the AI wiki; color tokens come from the dashboard theme."""

WIKI_STYLE = """<style>
.st-key-wiki_workspace {
  --wk-line:var(--tn-border, color-mix(in srgb,currentColor 12%,transparent));
  --wk-muted:var(--tn-muted, color-mix(in srgb,currentColor 72%,transparent));
  --wk-accent:var(--tn-accent,#3182f6);
  font-variant-numeric:tabular-nums;
}
.st-key-wiki_heading {padding-bottom:12px; border-bottom:1px solid var(--wk-line)}
.st-key-wiki_heading h1.wk-heading {padding:0 12px 0 0!important; font-weight:600; line-height:1.4; font-size:24px!important; margin:0}
.st-key-wiki_workspace :is(h5,h6) {font-weight:600!important; padding:8px 0!important; margin:0}
.st-key-wiki_workspace [data-testid=stMetric] {padding:8px!important; border:0!important; background:none!important; box-shadow:none!important}
.st-key-wiki_workspace [data-testid=stMetricValue] {font-size:20px!important; font-weight:500!important}
.st-key-wiki_stats details summary {padding:8px 12px!important; min-height:36px}
.st-key-wiki_stats:has(details[open]) {flex-direction:column}
.st-key-wiki_stats:has(details[open]) > div {width:100%!important; flex:auto!important}
.st-key-wiki_workspace :is(button,a):focus-visible {outline:2px solid var(--wk-accent)!important; outline-offset:2px}
.st-key-wiki_graph_tools {padding-top:8px; border-top:1px solid var(--wk-line)}
.wk-tally {display:flex; flex-wrap:wrap; gap:4px 16px; align-items:center; color:var(--wk-muted); font-size:13px; line-height:1.8; padding:4px 0}
.wk-tally :is(strong,b) {color:var(--tn-text,inherit); font-weight:500; font-variant-numeric:tabular-nums}
.wk-tally strong {font-size:16px}
.wk-tally i {display:inline-block; width:8px; height:8px; margin-right:4px; border-radius:50%}
.st-key-wiki_workspace iframe[srcdoc] {border-radius:12px; outline:1px solid var(--wk-line)}
.st-key-wiki_workspace :is([class*="st-key-wiki_tree_"],[class*="st-key-wiki_related_"],[class*="st-key-wiki_split_child_"]) button {
  justify-content:flex-start; text-align:left; min-height:32px!important; padding:4px 8px!important;
  color:inherit!important; background:transparent!important; border:0!important; border-radius:8px!important;
}
.st-key-wiki_workspace :is([class*="st-key-wiki_tree_"],[class*="st-key-wiki_related_"],[class*="st-key-wiki_split_child_"]) button p {
  text-align:left; font-size:14px!important; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;
}
.st-key-wiki_workspace [class*="st-key-wiki_tree_"] button[kind=primary] {
  background:color-mix(in srgb,var(--wk-accent) 14%, transparent)!important; box-shadow:inset 3px 0 var(--wk-accent)!important;
}
.st-key-wiki_workspace [class*="st-key-wiki_tree_"] button:hover {background:var(--tn-panel2,var(--wk-line))!important}
.st-key-wiki_workspace [class*="st-key-wiki_insight_"] {border-bottom:1px solid var(--wk-line); padding:12px 0 16px}
.st-key-wiki_workspace [class*="st-key-onto_open_"] button {padding:4px 0!important; text-align:left; color:var(--tn-text,inherit)!important}
.st-key-wiki_workspace [class*="st-key-onto_open_"] button p {font-size:17px!important; font-weight:600!important}
.st-key-wiki_workspace [class*="st-key-onto_open_"] button:hover p {text-decoration:underline; text-underline-offset:4px}
.st-key-wiki_workspace [class*="st-key-wiki_insight_"] [data-testid=stCaptionContainer] {margin-top:8px}
.st-key-wiki_workspace .st-key-wiki_reader {
  position:fixed!important; z-index:900; top:64px; bottom:16px; right:16px;
  width:clamp(416px,36vw,600px)!important; max-width:calc(100vw - 32px)!important; height:auto!important;
  padding:0 24px 24px; overflow:auto; overscroll-behavior:contain; scrollbar-width:thin;
  background:var(--tn-panel,var(--background-color,Canvas))!important; color:var(--tn-text,inherit);
  box-shadow:0 8px 32px #0002; border:1px solid var(--wk-line); border-radius:16px;
}
.st-key-wiki_reader_bar {position:sticky!important; top:0; z-index:2; background:var(--tn-panel,var(--background-color,Canvas));
  padding:12px 0; border-bottom:1px solid var(--wk-line); flex-wrap:nowrap!important}
.st-key-wiki_reader_bar .wk-context {font-weight:600; line-height:1.5; font-size:14px; overflow-wrap:anywhere}
.st-key-wiki_reader_bar .st-key-wiki_reader_close {flex-shrink:0!important}
.st-key-wiki_mode_toggle {scroll-margin-top:80px}
.st-key-wiki_workspace :is(.st-key-wiki_reader,.st-key-wiki_article) {overflow-wrap:anywhere; word-break:keep-all}
.st-key-wiki_workspace :is(.st-key-wiki_reader,.st-key-wiki_article) :is(p,li) {line-height:1.8}
.st-key-wiki_workspace .wk-title {font-size:22px; line-height:1.45; margin:8px 0; font-weight:600}
.st-key-wiki_workspace :is(.wk-h2,.wk-h3) {font-weight:600; margin:20px 0 8px; scroll-margin:96px}
.st-key-wiki_workspace .wk-infobox {float:none; width:100%; padding:8px 12px; margin:12px 0 16px; font-size:14px}
.st-key-wiki_workspace .wk-infobox .wk-ib-title {display:none}
.st-key-wiki_workspace .wk-infobox table {table-layout:fixed}
.st-key-wiki_workspace .wk-infobox th {width:28%; white-space:normal}
.st-key-wiki_reader .wk-refs li {scroll-margin:96px}
@media (max-width:760px) {
  .st-key-wiki_workspace .st-key-wiki_reader {inset:auto 0 0; width:100vw!important; max-width:100vw!important;
    height:82dvh!important; border-radius:16px 16px 0 0; padding:0 16px calc(16px + env(safe-area-inset-bottom))}
  .st-key-wiki_heading {gap:8px!important}
  .st-key-wiki_heading h1.wk-heading {font-size:20px!important; padding-right:4px!important}
  .st-key-wiki_workspace [data-testid=stHorizontalBlock]:has([data-testid=stMetric]) > [data-testid=stColumn] {min-width:40%!important; flex:1 1 40%!important}
  .wk-tally {gap:4px 12px}
}
</style>"""
