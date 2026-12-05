Third-party files served with the app, copied unmodified from the npm packages below
(source maps omitted). Nothing is loaded from a CDN at runtime.

maplibre-gl/   MapLibre GL JS 6.21.0
               https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-6.21.0.tgz
               https://github.com/maplibre/maplibre-gl-js
               BSD-3-Clause, see maplibre-gl/LICENSE.txt
               dist/maplibre-gl.mjs, dist/maplibre-gl-worker.mjs, dist/maplibre-gl.css.
               ES modules only; the main module loads the worker from the same directory.
               Needs WebGL 2.

uplot/         uPlot 1.6.32
               https://registry.npmjs.org/uplot/-/uplot-1.6.32.tgz
               https://github.com/leeoniya/uPlot
               MIT, see uplot/LICENSE
               dist/uPlot.esm.js, dist/uPlot.min.css.

98css/         98.css 0.1.21
               https://registry.npmjs.org/98.css/-/98.css-0.1.21.tgz
               https://github.com/jdan/98.css
               MIT, see 98css/LICENSE
               dist/98.css and the four ms_sans_serif*.woff/.woff2 fonts it references.
               The fonts are the FontStructions "MS Sans Serif" and "MS Sans Serif Bold" by "lou"
               (https://fontstruct.com/fontstructions/show/1384746 and /1384862), licensed CC BY-SA 3.0;
               their licence and readme files are in 98css/font-licence/.

katex/         KaTeX 0.19.1
               https://registry.npmjs.org/katex/-/katex-0.19.1.tgz, which matched the registry's integrity
               sha512-jG8uKntjSEcm2EpQOh0XturpPuuC9r3Sq5HLHdsFdWZT27E672SF19QEi+of0/YeOy15lDgRhKvr5614uRrEfA==
               https://github.com/KaTeX/KaTeX
               MIT, see katex/LICENSE
               dist/katex.min.js, dist/katex.min.css and the 20 dist/fonts/*.woff2 it references. The stylesheet also
               lists .woff and .ttf fallbacks, left out: every browser the app runs in takes the woff2 first.
