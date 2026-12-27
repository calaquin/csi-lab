(function () {
  'use strict';

  var form = document.getElementById('ha-test-form');
  var btn = document.getElementById('ha-test-btn');
  if (!form || !btn) return;

  form.addEventListener('submit', function () {
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = 'Testing connection…';
  });
})();
