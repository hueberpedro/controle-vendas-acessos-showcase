# Controle de Vendas de Acessos

Sistema web para controlar a venda de dispositivos de acesso (tags veiculares, controles e
tags de pedestre) em condomínios atendidos por uma empresa de portaria remota.

## O problema

O controle era feito em planilha: difícil saber quais tags estavam em cada condomínio, quais
já tinham sido vendidas, se o comprovante de pagamento tinha sido conferido e quem fez cada
lançamento. Com várias pessoas lançando ao mesmo tempo, o risco de vender a mesma tag duas
vezes ou liberar um acesso sem pagamento confirmado era real.

## A solução

Uma aplicação web local (roda em um computador da rede e é acessada pelo navegador das outras
estações) que centraliza cadastros, solicitações, vendas, comprovantes, log de auditoria e
backup — com regras de negócio no servidor e gravações seguras mesmo com uso simultâneo.

## Funcionalidades

- **Cadastros**: condomínios (endereço preenchido pelo CEP via ViaCEP/BrasilAPI), tipos de
  acesso com valores editáveis e usuários (administrador/operador).
- **Estoque por condomínio**: registro em lote das tags levadas a cada condomínio, com
  detecção de números duplicados antes de gravar.
- **Solicitações**: registro do pedido do morador com status que avança conforme as vendas.
- **Vendas múltiplas**: vários dispositivos (inclusive de tipos diferentes) na mesma operação,
  com um único comprovante reutilizável entre itens e operações.
- **Regra do comprovante**: venda sem comprovante conferido fica pendente e não é liberada;
  comprovante em PDF ou imagem, com validação do conteúdo do arquivo.
- **Veículo**: validação de placa (formato antigo e Mercosul) e preenchimento opcional de
  modelo/cor por serviço de consulta contratado (configurável, com cache e limite de uso).
- **Log de auditoria** somente leitura (o banco bloqueia alteração/exclusão), exportável em CSV.
- **Backup e restauração** pela interface, com verificação, cópia de segurança prévia e
  registro em log; migrações de banco fazem cópia antes de alterar qualquer coisa.
- **Rede local**: servidor waitress, scripts para Windows (iniciar, liberar firewall,
  instalar como tarefa 24h, parar) e Linux/Mac.
- **Importação** inicial de condomínios a partir de planilha Excel (`tools/importar_planilha.py`).

## Stack

- Python 3.10+ · Flask · waitress
- SQLite (WAL, `busy_timeout`, triggers de log imutável)
- HTML/CSS/JavaScript sem framework no front-end
- openpyxl (importação Excel) · comprovantes em PDF/imagem · exportação CSV
- pytest

## Como rodar

```bash
pip install -r requirements.txt
python app.py
# abra http://127.0.0.1:5000
```

No Windows, também é possível usar `iniciar.bat`; no Linux/Mac, `./iniciar.sh`.

Na primeira execução, a tela **Primeiro acesso** pede a criação do usuário administrador —
defina ali a sua senha (não há credencial padrão; guarde-a em local seguro e crie um usuário
para cada pessoa da equipe). Configurações opcionais (host, porta, pasta de backup, serviço
de consulta de placa) ficam em `config.env`, a partir de `config.env.example` — esse arquivo
não deve ir para o Git.

Dados reais (`data/`, `backups/`, bancos `.db`, planilhas e comprovantes) ficam fora do
controle de versão, conforme o `.gitignore`.

## Testes

```bash
python -m pytest -q
```

A suíte cobre o fluxo completo: venda de vários dispositivos, reuso de comprovante, lote de
tags, solicitações, consulta de placa com servidor simulado, log imutável, backup/restauração,
permissões, CSRF e concorrência entre estações. O teste de migração de banco antigo depende
de uma fixture binária que não acompanha esta cópia pública; sem ela, ele é pulado
automaticamente.

---

Projeto de portfólio de **Hueber Pedro**. Esta é uma cópia de vitrine, sanitizada: sem marca
de empresa, sem dados reais de clientes/condomínios e sem credenciais.
