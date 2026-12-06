// Typesets the page's math with the KaTeX the app itself ships (copied into _static/vendor/katex at build time),
// in place of MathJax from a CDN. Sphinx adds this file only to pages with math, as its mathjax_path.
(() => {
  const base = new URL('vendor/katex/', document.currentScript.src);
  document.head.append(Object.assign(document.createElement('link'), { rel: 'stylesheet', href: base + 'katex.min.css' }));
  const render = () => {
    for (const el of document.querySelectorAll('.math')) {
      const tex = el.textContent.trim().replace(/^\\[[(]/, '').replace(/\\[\])]$/, '');
      self.katex.render(tex, el, { displayMode: el.tagName === 'DIV', throwOnError: false });
    }
  };
  const script = Object.assign(document.createElement('script'), { src: base + 'katex.min.js' });
  script.onload = () => (document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', render) : render());
  document.head.append(script);
})();
