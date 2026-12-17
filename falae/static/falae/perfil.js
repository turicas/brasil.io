(function () {
  const pais = document.getElementById('id_pais');
  const uf = document.getElementById('id_uf');
  const municipio = document.querySelector('label[for="id_municipio"]');

  function atualizarLocalidade() {
    const brasil = pais.value === 'BR';
    municipio.textContent = brasil ? 'Município:' : 'Cidade ou localidade:';
    uf.options[0].text = brasil ? 'Selecione o estado' : 'Fora do Brasil';
    uf.disabled = !brasil;
    uf.required = brasil;
    if (!brasil) uf.value = '';
  }

  pais.addEventListener('change', atualizarLocalidade);
  atualizarLocalidade();
})();
