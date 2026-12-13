(function () {
  const $ = (s, r = document) => r.querySelector(s);
  const titulo = (t) => (t || "").toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase());

  // ---------- CEP -> endereço (ViaCEP, com BrasilAPI de reserva)
  const cep = $('input[name="cep"]');
  if (cep && $('input[name="logradouro"]')) {
    const msg = document.createElement("small");
    msg.className = "dica";
    cep.parentNode.appendChild(msg);
    const set = (nome, v, so_vazio) => {
      const el = $('input[name="' + nome + '"]');
      if (el && v && (!so_vazio || !el.value)) el.value = v;
    };
    const preencher = (e) => {
      set("logradouro", e.logradouro); set("bairro", e.bairro); set("cidade", e.cidade);
      set("uf", e.uf); set("complemento", e.complemento, true);
      msg.textContent = "Endereço preenchido pelo CEP — confira e informe o número.";
      const n = $('input[name="numero"]'); if (n && !n.value) n.focus();
    };
    let ultimo = "";
    const buscar = async () => {
      const d = cep.value.replace(/\D/g, "");
      if (d.length !== 8 || d === ultimo) return;
      ultimo = d;
      msg.textContent = "Buscando endereço…";
      try {
        const r = await fetch("https://viacep.com.br/ws/" + d + "/json/");
        const j = await r.json();
        if (j.erro) throw new Error("nao_encontrado");
        return preencher({ logradouro: j.logradouro, bairro: j.bairro, cidade: j.localidade, uf: j.uf, complemento: j.complemento });
      } catch (e1) {
        try {
          const r = await fetch("https://brasilapi.com.br/api/cep/v2/" + d);
          if (!r.ok) throw new Error("nao_encontrado");
          const j = await r.json();
          return preencher({ logradouro: j.street, bairro: j.neighborhood, cidade: j.city, uf: j.state });
        } catch (e2) {
          msg.textContent = "CEP não encontrado ou sem internet — preencha o endereço manualmente.";
        }
      }
    };
    cep.addEventListener("input", () => {
      let d = cep.value.replace(/\D/g, "").slice(0, 8);
      cep.value = d.length > 5 ? d.slice(0, 5) + "-" + d.slice(5) : d;
      if (d.length === 8) buscar();
    });
    cep.addEventListener("blur", buscar);
  }

  // ---------- Placa -> modelo e cor (serviço configurado no servidor)
  const placa = $('input[name="placa"]');
  if (placa && $('input[name="modelo"]')) {
    const modelo = $('input[name="modelo"]'), cor = $('input[name="cor"]');
    const barra = document.createElement("div");
    barra.className = "acoes";
    barra.innerHTML = '<button type="button" class="btn pequeno sec">Consultar placa</button><small class="dica"></small>';
    placa.parentNode.appendChild(barra);
    const btn = $("button", barra), msg = $("small", barra);
    let consultada = "";
    const consultar = async (forcar) => {
      const v = placa.value.replace(/[^A-Za-z0-9]/g, "").toUpperCase();
      if (!/^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$/.test(v)) { if (forcar) msg.textContent = "Digite a placa completa."; return; }
      if (!forcar && (v === consultada || (modelo.value && cor.value))) return;
      consultada = v;
      msg.textContent = "Consultando…";
      try {
        const r = await fetch("/api/placa/" + v);
        const j = await r.json();
        if (!r.ok) { msg.textContent = j.erro || "Consulta indisponível — preencha manualmente."; return; }
        let m = j.modelo || "";
        if (j.marca && !m.toLowerCase().startsWith(j.marca.toLowerCase())) m = (j.marca + " " + m).trim();
        if (m) modelo.value = titulo(m);
        if (j.cor) cor.value = titulo(j.cor);
        msg.textContent = "Preenchido pela consulta" + (j.ano ? " (ano " + j.ano + ")" : "") + " — confira com o veículo.";
      } catch (e) { msg.textContent = "Sem conexão com a consulta — preencha manualmente."; }
    };
    btn.addEventListener("click", () => consultar(true));
    placa.addEventListener("input", () => { if (placa.value.replace(/[^A-Za-z0-9]/g, "").length === 7) consultar(false); });
    placa.addEventListener("blur", () => consultar(false));
  }

  // ---------- Lote de tags: contador
  const lote = $('textarea[name="numeros"]');
  if (lote) {
    const info = $("#contador-tags");
    const conta = () => {
      const n = new Set(lote.value.toUpperCase().split(/[\s,;]+/).filter(Boolean)).size;
      if (info) info.textContent = n + " tag(s) identificada(s)";
    };
    lote.addEventListener("input", conta); conta();
  }

  // ---------- Nova venda: seleção de várias tags e total da operação
  const listaTags = $("#lista-tags"), fc = $("#filtro_cond"), ft = $("#filtro_tipo");
  if (listaTags && fc) {
    const opcoes = Array.from(listaTags.querySelectorAll(".tag-disponivel"));
    const caixas = opcoes.map((opcao) => $("input[type=checkbox]", opcao));
    const info = $("#contador-disp"), totalEl = $("#total-venda");
    const moeda = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
    const atualizar = () => {
      opcoes.forEach((opcao) => {
        opcao.hidden = Boolean((fc.value && opcao.dataset.cond !== fc.value) ||
          (ft && ft.value && opcao.dataset.tipo !== ft.value));
      });
      const marcadas = caixas.filter((caixa) => caixa.checked);
      const total = marcadas.reduce((soma, caixa) => soma + Number(caixa.dataset.preco || 0), 0);
      if (info) info.firstChild.textContent = marcadas.length + " tag(s) selecionada(s). Total: ";
      if (totalEl) totalEl.textContent = moeda.format(total / 100);
    };
    fc.addEventListener("change", atualizar);
    if (ft) ft.addEventListener("change", atualizar);
    caixas.forEach((caixa) => caixa.addEventListener("change", atualizar));
    atualizar();
  }

  // ---------- Seleção de comprovante existente desativa a entrada de um novo
  const comprovanteSelect = $('select[name="comprovante_id"]');
  if (comprovanteSelect) {
    const camposNovos = ['input[name="data_pagamento"]', 'select[name="forma_pagamento"]',
      'input[name="comprovante_numero"]', 'input[name="comprovante_arquivo"]']
      .map((s) => $(s)).filter(Boolean);
    const atualizarComprovante = () => camposNovos.forEach((campo) => { campo.disabled = Boolean(comprovanteSelect.value); });
    comprovanteSelect.addEventListener("change", atualizarComprovante);
    atualizarComprovante();
  }
})();
