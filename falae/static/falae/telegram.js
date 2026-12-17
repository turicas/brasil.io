(() => {
  const fuso = document.getElementById('fuso_horario');
  if (fuso && !document.getElementById('erro')) {
    const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (Array.from(fuso.options).some(opcao => opcao.value === local)) fuso.value = local;
  }
  const copiar = document.getElementById('copiar');
  if (!copiar) return;
  copiar.hidden = false;
  copiar.addEventListener('click', async () => {
    const comando = document.getElementById('comando');
    const aviso = document.getElementById('copia');
    try {
      await navigator.clipboard.writeText(comando.value);
      aviso.textContent = 'Comando copiado.';
    } catch {
      comando.focus();
      comando.select();
      aviso.textContent = 'Copie o texto selecionado.';
    }
  });
})();
