'use strict';

document.getElementById('reload').addEventListener('click', () => {
  document.getElementById('frame').contentWindow.location.reload();
});
