fetch('data.json').then(r => r.json()).then(d => {
  const p = document.createElement('p'); p.id = 'dyn'; p.textContent = d.msg;
  document.querySelector('main').appendChild(p);
});
