/* Bandeau commun à tous les numéros du Brief : retour au site, numéro précédent et suivant, mesure d'audience.
   Chaque numéro n'a besoin que de cette ligne avant </body> :
   <script src="../brief-nav.js" defer></script>
   L'ordre des numéros est lu dans les archives de newsletter.html : rien à mettre à jour ici. */
(function () {
  var base = new URL('.', document.currentScript.src);

  var gc = document.createElement('script');
  gc.async = true;
  gc.dataset.goatcounter = 'https://raphdav.goatcounter.com/count';
  gc.src = 'https://gc.zgo.at/count.js';
  document.head.appendChild(gc);

  var css = document.createElement('style');
  css.textContent =
    ".bn{box-sizing:border-box;max-width:640px;margin:0 auto;padding:16px 16px 0;display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center;justify-content:space-between;font:600 15px/1.4 'Source Sans 3',-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif}" +
    ".bn a{color:#1c2b46;text-decoration:none;padding:6px 0}.bn a:hover{text-decoration:underline}.bn a:focus-visible{outline:2px solid #2e4a7c;outline-offset:3px}" +
    ".bn span{display:flex;gap:18px}" +
    ".bn-end{align-items:stretch;padding:4px 16px 32px;gap:12px}" +
    ".bn-end a{flex:1 1 220px;box-sizing:border-box;background:#fff;border:1px solid #dfe3e8;border-radius:12px;padding:14px 18px}" +
    ".bn-end a:hover{border-color:#2e4a7c;text-decoration:none}" +
    ".bn-end small{display:block;font-weight:400;font-size:13px;color:#5d6675}" +
    // Sur téléphone : marges réduites et titre plus petit, pour que rien ne déborde de l'écran
    "@media(max-width:480px){body>table>tbody>tr>td{padding:12px 6px!important}" +
    "body>table table td[style*='32px']{padding-left:16px!important;padding-right:16px!important}" +
    "body>table div[style*='font-size:44px']{font-size:38px!important}}" +
    "@media print{.bn{display:none}}";
  document.head.appendChild(css);

  function link(href, text, title) {
    var a = document.createElement('a');
    a.href = href;
    a.textContent = text;
    if (title) a.title = title;
    return a;
  }

  var top = document.createElement('nav');
  top.className = 'bn';
  top.setAttribute('aria-label', 'Navigation du Brief');
  top.appendChild(link(new URL('index.html', base), '← Raphaël Davoust'));
  var right = document.createElement('span');
  right.appendChild(link(new URL('newsletter.html', base), 'Tous les numéros'));
  top.appendChild(right);
  document.body.insertBefore(top, document.body.firstChild);

  fetch(new URL('newsletter.html', base)).then(function (r) {
    if (!r.ok) throw new Error(r.status);
    return r.text();
  }).then(function (t) {
    var doc = new DOMParser().parseFromString(t, 'text/html');
    var list = Array.prototype.map.call(doc.querySelectorAll('.issues li'), function (li) {
      var a = li.querySelector('a');
      return { url: new URL(a.getAttribute('href'), base), n: li.querySelector('.mono').textContent.trim(), t: a.textContent.trim() };
    });
    var i = list.findIndex(function (x) { return x.url.pathname === location.pathname; });
    if (i < 0) return;
    var older = list[i + 1], newer = list[i - 1];
    if (older) right.insertBefore(link(older.url, '‹ ' + older.n, older.t), right.firstChild);
    if (newer) right.appendChild(link(newer.url, newer.n + ' ›', newer.t));

    var end = document.createElement('nav');
    end.className = 'bn bn-end';
    end.setAttribute('aria-label', 'Autres numéros');
    [[older, 'Numéro précédent · '], [newer, 'Numéro suivant · ']].forEach(function (p) {
      if (!p[0]) return;
      var a = link(p[0].url, ''), s = document.createElement('small');
      s.textContent = p[1] + p[0].n;
      a.appendChild(s);
      a.appendChild(document.createTextNode(p[0].t));
      end.appendChild(a);
    });
    document.body.appendChild(end);
  }).catch(function () { /* sans les archives, le retour au site reste affiché */ });
})();
