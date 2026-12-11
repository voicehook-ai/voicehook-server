/* Theme der Kontoseite vor dem ersten Bild (wie aufladen.html): localStorage 'vh-theme-v1', sonst dunkel. */
(function () {
  var pref;
  try { pref = localStorage.getItem('vh-theme-v1'); } catch (e) {}
  if (pref === 'light') document.body.classList.add('theme-light');
})();
