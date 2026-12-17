# Ravencoin Miner GUI — KawPow

Aplicativo em Python (Tkinter) para orquestrar a mineração de **Ravencoin (RVN)** em uma máquina sua e acompanhar a produção em tempo real. O código foi esboçado com o modelo **Nemotron** (`nvidia/nemotron-3-ultra-550b-a55b`) via API da NVIDIA e depois revisado, corrigido e testado localmente.

> **Importante:** para minerar de verdade em GPU, use um minerador nativo (T-Rex, lolMiner, SRBMiner-MULTI ou TeamRedMiner): o app inicia o binário como subprocesso, consulta a API HTTP local e a API do pool e mostra tudo na interface. O projeto também inclui um **modo didático em Python puro** (`python_miner.py`), com KawPow implementado do zero (Keccak, cache leve, L1 cache, hash ProgPoW 0.9.4 da Ravencoin e cliente Stratum próprio). Ele é correto e funcional, mas roda em CPU, na casa de poucos H/s — milhões de vezes mais lento que uma GPU — e serve para **estudar** o algoritmo, não para gerar renda.

## Recursos

- Inicia/para o minerador nativo com os argumentos corretos para KawPow.
- Mostra **hashrate**, **shares aceitos/rejeitados** e **uptime**.
- Mostra **saldo no pool**, **total pago** e **workers** (2Miners, HeroMiners e formatos genéricos).
- Mostra **estimativa de RVN/dia** usando o hashrate da rede Ravencoin.
- Botão **Transferir para carteira**:
  - Sem RPC habilitado: explica que o pool paga automaticamente para a carteira configurada e abre o painel do pool.
  - Com RPC de um nó Ravencoin habilitado: consulta o saldo do nó, pede confirmação e envia todo o saldo para a carteira via `sendtoaddress`.
- Modo **DEMO** para testar a interface sem GPU/minerador.
- Modo **`python`** (didático): KawPow completo em Python puro, com cache leve por época, sem alocar o DAG de ~6 GB, vários processos trabalhadores em memória compartilhada, cliente Stratum para 2Miners/kawpow-stratum-pool e API local de estatísticas.
- **Limite de recursos no modo Python:** por padrão usa no máximo **90% dos núcleos lógicos** (ex.: 7 de 8, 9 de 10), aceita limite de CPU entre 5% e 90% com teto rígido de 90%, aplica throttle cooperativo se o uso medido passar do limite e reduz trabalhadores para caber em **90% da memória RAM**.
- Log em tempo real e validação de endereço Ravencoin (base58check).
- Somente biblioteca padrão do Python; nenhuma dependência externa. (`pycryptodome` é opcional e acelera apenas o Keccak do modo Python.)

## Arquivos

| Arquivo | Função |
|---|---|
| `rvn_miner_gui.py` | Interface Tkinter, configuração, threads de polling e transferência |
| `miner_adapters.py` | Adaptadores de T-Rex, lolMiner, SRBMiner, TeamRedMiner, modo Python e DEMO |
| `wallet_services.py` | Estatísticas de pool, hashrate da rede e cliente JSON-RPC |
| `rvn_address.py` | Validação de endereço Ravencoin |
| `py_kawpow.py` | KawPow didático em Python puro: Keccak-f[1600]/f[800], cache leve, L1 cache, DAG sob demanda e hash |
| `py_stratum.py` | Cliente Stratum (subscribe/authorize/notify/set_target/submit) com reconexão |
| `python_miner.py` | Executável do modo didático: workers, guarda de 90%, API HTTP `/stats` e `/stop` |
| `tests/test_core.py` | Testes unitários do modo nativo/interface (30 testes) |
| `tests/test_python_mode.py` | Testes do modo Python: Keccak, KawPow, Stratum, adaptador e limites (23 testes) |
| `config.example.json` | Exemplo de configuração |
| `scripts/` | Prompts usados com o Nemotron e cliente de geração |

## Requisitos

- **Python 3.9 ou superior** com Tkinter.
  - Para o modo Python, `pycryptodome` é **opcional e recomendado**: `pip install pycryptodome`. Sem ele o Keccak roda em Python puro e a geração do cache leve pode levar de vários minutos a dezenas de minutos na primeira vez. Defina `KAWPOW_PURE_PYTHON=1` para forçar o Keccak em Python puro mesmo se `pycryptodome` estiver instalado.
  - Windows: o instalador oficial do python.org já inclui Tkinter.
  - Linux (Debian/Ubuntu): `sudo apt install python3 python3-tk`.
  - macOS: funciona para o modo DEMO, mas mineração RVN em Mac não é competitiva.
- Para os modos nativos (recomendado para GPU), um **minerador nativo** baixado de fonte oficial:
  - **NVIDIA:** [T-Rex](https://github.com/trexminer/T-Rex/releases) ou [lolMiner](https://github.com/Lolliedieb/lolMiner-releases)
  - **AMD:** [TeamRedMiner](https://github.com/todxx/TeamRedMiner/releases) ou [lolMiner](https://github.com/Lolliedieb/lolMiner-releases)
  - **CPU/AMD:** [SRBMiner-MULTI](https://github.com/doktor83/SRBMiner-Multi/releases) — CPU em KawPow é bem lenta e raramente vale a pena.
- Uma carteira Ravencoin (a padrão já vem configurada com `RQ68mmPT5ZidMo92RcugrvCmWtmTw9j5Kx`; confirme que é a sua).

## Como rodar

```bash
cd rvn-miner-gui
python3 rvn_miner_gui.py
```

No Windows, use `py -3 rvn_miner_gui.py` ou dê dois cliques em `start.bat`.
No Linux/macOS, `./start.sh` (após `chmod +x start.sh`).

### Configuração

O app lê/grava `config.json` na pasta do script. Os campos principais:

- `wallet`: endereço RVN que recebe os pagamentos do pool. **O pool paga diretamente para ele**; o app não precisa (e não deve receber) a chave privada.
- `worker`: nome da rig.
- `pool_host` / `pool_port`: por exemplo `rvn.2miners.com` / `6060` (stratum TCP do 2Miners); para SSL use a porta SSL indicada pelo seu pool.
- `miner_type`: `t-rex`, `lolminer`, `srbminer`, `teamredminer`, `python` ou `demo`.
- `miner_path`: caminho completo do executável do minerador (ex.: `C:\miners\t-rex.exe`). Ignorado nos modos `python` e `demo`.
- `api_host` / `api_port`: API local do minerador (padrão `127.0.0.1:4067`, porta padrão do T-Rex; o app passa a porta explicitamente para todos os mineradores).
- `pool_stats_url`: URL da API do pool, com `{wallet}`. Para 2Miners: `https://rvn.2miners.com/api/accounts/{wallet}`.
- `network_stats_url`: endpoint para hashrate da rede (padrão `https://rvn.2miners.com/api/stats`).
- `extra_args`: lista JSON de argumentos extras do minerador, ex.: `["--intensity", "20"]`. No modo `python`, apenas `--ssl` e `--no-disk-cache` são repassados; os demais são ignorados (o preset padrão do T-Rex não quebra o modo Python).
- `python_cpu_limit_percent`: limite de CPU do modo `python`, de 5 a 90 (padrão **90**). O valor é convertido em `--cpu-limit` (fração de 0,05 a 0,90) e nunca ultrapassa 90%.

### Argumentos por minerador

O app monta a linha de comando automaticamente:

- T-Rex: `-a kawpow -o stratum+tcp://HOST:PORT -u CARTEIRA.WORKER -p SENHA --api-bind-http 127.0.0.1:4067`
- lolMiner: `--algo KAWPOW --pool HOST:PORT --user CARTEIRA.WORKER --pass SENHA --apihost 127.0.0.1 --apiport 4068`
- SRBMiner: `--algorithm kawpow --pool HOST:PORT --wallet CARTEIRA.WORKER --password SENHA --api-enable --api-port 4068`
- TeamRedMiner: `-a kawpow -o stratum+tcp://HOST:PORT -u CARTEIRA.WORKER -p SENHA --api_listen 127.0.0.1:4068`
- Python (didático): `python -u python_miner.py --wallet CARTEIRA --worker WORKER --pool-host HOST --pool-port PORT --pool-password SENHA --api-host 127.0.0.1 --api-port 4067 --cpu-limit 0.90`

Use `extra_args` para ajustes de performance (intensidade, power limit, fan, etc.) conforme a documentação do minerador escolhido.

## Modo didático em Python puro (KawPow em Python)

Selecione **`python`** no campo *Minerador* da interface (ou rode `python3 python_miner.py ...` direto) para usar o minerador didático. Ele **não usa a GPU** e não substitui o T-Rex/lolMiner para mineração real.

### O que é implementado

- **Keccak-f[1600]** (Keccak-256/512 com padding original `0x01`, não o SHA-3/NIST) e **Keccak-f[800]** de 22 rodadas do ProgPoW.
- **Cache leve por época** (64 bytes por item; ~16,8 MB na época 0 e ~98 MB na época 622), com as 3 rodadas de embaralhamento e salvamento em `cache/` ao lado do script para reutilizar nas próximas execuções.
- **L1 cache** de 16 KiB (primeiros 512 itens de 2048 bits do DAG) mantido em memória.
- **Itens de 2048 bits do DAG calculados sob demanda** a partir do cache leve (512 rodadas de FNV por item). O DAG completo (~6,3 GB na época 622) **não é alocado**.
- **KawPow/ProgPoW 0.9.4 da Ravencoin**: 64 rodadas, 16 lanes × 32 registradores, RNG KISS99, 11 acessos ao L1 cache e 18 operações matemáticas por rodada, constantes `RAVENCOINKAWPOW`, redução FNV e Keccak-f[800] final.
- **Cliente Stratum próprio** (TCP ou SSL): `mining.subscribe`, `mining.authorize`, `mining.set_target`, `mining.set_difficulty`, `mining.set_extranonce`, `mining.notify` de 7 parâmetros (2Miners/`kawpow-stratum-pool`) e de 4 parâmetros, e `mining.submit` no formato STRATUM com prefixo `0x` em nonce/header/mix. Reconecta automaticamente e trata respostas aceitas/rejeitadas.
- **API HTTP local** em `http://127.0.0.1:API_PORT/stats` (consumida pela GUI) e `POST /stop` (encerramento limpo dos workers e da memória compartilhada).

Os vetores oficiais de teste do `cpp-kawpow` para as épocas 0 e 4 (blocos 0, 49, 50, 99 e 30000) foram conferidos localmente, além do seed hash da época 622 capturado do 2Miners e de um teste ponta a ponta com pool Stratum simulado localmente (subscribe → authorize → notify → submit → accepted → `/stop`).

### Desempenho esperado e aviso

- Com `pycryptodome`, cada hash KawPow em Python leva cerca de **0,3–0,5 s por worker**; a geração do cache leve da época 622 leva poucos segundos. Em 8 núcleos com 7 workers, o hashrate fica na casa de **poucos H/s a algumas dezenas de H/s**.
- Sem `pycryptodome`, o hash continua funcionando, mas o cache leve é construído com Keccak em Python puro: aproximadamente **5 minutos na época 0** e **~30 minutos na época 622** na primeira execução (depois fica salvo em `cache/`). O L1 cache é gerado depois e leva alguns segundos.
- A rede Ravencoin opera na casa de **TH/s**. Alguns H/s não têm chance prática de encontrar shares: o modo serve para aprender, depurar e demonstrar o algoritmo. O log avisa isso ao iniciar; a GUI mostra o hashrate real e a estimativa de RVN/dia (que ficará `0.0000`).

### Limite de 90% do hardware

O limite de 90% vale para **CPU e memória** neste modo (a GPU não é usada). O padrão é `python_cpu_limit_percent = 90`:

- **Núcleos:** o número de processos trabalhadores é `max(1, floor(núcleos_lógicos × limite))`, com limite máximo de 0,90. Em uma máquina de 8 núcleos lógicos são 7 workers (87,5%); em 10, são 9 (90%); em 12, são 10 (83,3%). Nunca ultrapassa 90% (exceto o mínimo de 1 worker em máquinas de 1 núcleo).
- **Uso medido:** o processo principal mede o tempo de CPU dos workers + processo principal e, se a fração da máquina passar do limite, aplica um *throttle* cooperativo (pausa curta entre hashes) e registra no log. Como os workers já param em `floor(0,9 × núcleos)`, o uso típico fica em ~87–90%.
- **Memória:** a soma estimada (cache leve + ~60 MB por worker + base) precisa caber em 90% da RAM total; se não couber, o número de workers é reduzido automaticamente. Em máquinas muito pequenas o modo recusa iniciar com mensagem clara em vez de estourar a memória.
- Na GUI, o campo **Limite CPU (%)** aceita valores de 5 a 90 e a barra de status mostra o uso de CPU/RAM reportado pelo minerador durante a mineração.

Se o objetivo for limitar o consumo da **GPU** a ~90%, use um minerador nativo com `power limit`/`intensity` em `extra_args` (veja a seção do T-Rex abaixo) e/ou os limites de temperatura do preset.

### Uso pela linha de comando

```bash
python3 python_miner.py --wallet RQ68mmPT5ZidMo92RcugrvCmWtmTw9j5Kx --worker rig1 \
  --pool-host rvn.2miners.com --pool-port 6060 \
  --api-host 127.0.0.1 --api-port 4067 --cpu-limit 0.90
```

Opções úteis: `--workers N` (limitado ao teto de 90%), `--cache-dir PASTA` (padrão: `cache/` ao lado do script), `--no-disk-cache`, `--ssl` (Stratum TLS; use a porta SSL indicada pelo seu pool) e `--pool-password`. No Windows use `py -3 python_miner.py ...`. O cache leve é gravado de forma atômica e pode ocupar ~100 MB por época; apague a pasta `cache/` se quiser liberar espaço.

### Observações técnicas do protocolo

- O `mining.notify` do 2Miners/`kawpow-stratum-pool` traz `[job_id, header_hash, seed_hash, share_target, clean_jobs, height, bits]`; o epoch é `height // 7500` e o `seed_hash` recebido foi conferido contra a cadeia de Keccak-256 da época.
- O `mining.submit` envia `[carteira.worker, job_id, "0x"+nonce(16 hex), "0x"+header_hash, "0x"+mix_hash]`, com o nonce em big-endian hexadecimal e começando pelo prefixo do extranonce recebido no subscribe (prefixo nos bits mais significativos, como no kawpowminer).
- O pool 2Miners paga automaticamente para a carteira; o botão *Transferir para carteira* continua funcionando apenas com RPC de nó local, como nos outros modos.

## NVIDIA — preset recomendado (T-Rex)

Para GPU NVIDIA, o **T-Rex** é a opção mais direta. O `config.example.json` já vem com:

- `miner_type`: `t-rex`
- `api_port`: `4067` (API HTTP padrão do T-Rex; o app usa `--api-bind-http`)
- `extra_args`: `["--temperature-limit", "80", "--temperature-start", "70"]` (desliga a GPU acima de 80 °C e religa ao esfriar para 70 °C)

Ajustes úteis via `extra_args` (veja `t-rex --help` para a sua versão):

- **Intensidade:** `["-i", "20"]` (faixa 8–25; o padrão é automático). Teste 20–22 e compare o hashrate estável.
- **Power limit:** `["--pl", "75"]` no Windows (percentual) ou `["--pl", "200"]` no Linux (watts). Normalmente exige executar o app como administrador/root.
- **Fan alvo:** `["--fan", "t:70"]` no Windows (mantém o núcleo a ~70 °C).
- **GPU também usada para vídeo:** `["--low-load", "1"]` reduz a carga quando possível.
- **Overclock:** `--cclock` / `--mclock` / `--lock-cclock` também existem, mas comece em stock e suba aos poucos.

Requisitos: driver NVIDIA recente e o executável `t-rex.exe` baixado de [github.com/trexminer/T-Rex/releases](https://github.com/trexminer/T-Rex/releases). O T-Rex cobra 1% de dev fee. Se o Windows Defender sinalizar o binário, é porque ele é empacotado com protetor de código (o próprio README do T-Rex explica); baixe apenas do repositório oficial e confira o hash quando disponível.

Se usar **lolMiner** em vez do T-Rex, limpe o `extra_args` (as flags de temperatura acima são específicas do T-Rex) e use as opções equivalentes do lolMiner.

## Pagamentos e o botão "Transferir"

Na mineração em pool, **não existe transferência a cada 20 minutos**: o pool acumula o saldo e paga automaticamente para o endereço configurado quando atinge o limiar mínimo dele (ex.: 10 RVN no 2Miners). Isso é o mais eficiente, pois evita taxas e mínimos de exchange.

O botão **Transferir para carteira** só movimenta fundos se você habilitar o **RPC de um nó Ravencoin** que tenha saldo na carteira do nó (por exemplo, solo mining com `ravencoin-qt`/`ravend`). Nesse caso, configure no `config.json` (ou na própria interface):

- `rpc_enabled`: `true`
- `rpc_url`: `http://127.0.0.1:8766`
- `rpc_user` / `rpc_password`: credenciais do `ravencoin.conf`

O botão então consulta `getbalance`, mostra o saldo, pede confirmação e chama `sendtoaddress` para enviar tudo para `wallet`, descontando a taxa do valor enviado. O saldo do pool **não** é acessível por RPC local; para ele, use o pagamento automático do pool.

## Performance e uso da máquina

- Mineração KawPow é limitada por **GPU** (hash rate), não por RAM. Não adianta alocar toda a RAM.
- Para máximo desempenho, use o minerador nativo mais adequado à sua GPU e ajuste `extra_args` (intensidade, clocks, power limit). Rodar a GPU a 100% de potência raramente é o melhor custo-benefício: limitar a 70–80% costuma perder pouco hash rate e reduzir muito consumo/calor.
- CPU em KawPow é muito lenta; prefira GPU. Se quiser usar CPU também, o SRBMiner pode ser configurado, mas o ganho é pequeno. O modo `python` é apenas didático e limitado a 90% de CPU/RAM.
- Feche jogos/outros usos intensos da GPU enquanto minerar.

## Segurança

- Baixe os mineradores apenas dos repositórios oficiais e confira checksums quando disponíveis.
- Mantenha `api_host` e o RPC em `127.0.0.1`; não exponha essas portas na internet.
- O app não armazena chaves privadas. O `config.json` pode conter a senha do RPC do nó local; proteja o arquivo.
- Mineradores nativos frequentemente cobram uma pequena dev fee (ex.: 1%); isso é normal e informado por cada projeto.

## Testes

```bash
python3 -m unittest discover -s tests -v
```

Os testes cobrem validação de endereço, montagem de comandos, parsers das APIs dos mineradores, normalização de estatísticas de pool, hashrate de rede, RPC, formatação da UI e o modo Python (vetores de Keccak em Python puro, seed da época 622, constantes/tamanhos de época, alvo, hash sintético determinístico, parsing de `mining.notify` de 7 e 4 parâmetros, `mining.set_target`/dificuldade/extranonce, fluxo subscribe → authorize → notify → submit → aceito/rejeitado sem rede, montagem do comando do adaptador, clamp de CPU e cálculo de workers com teto de 90%). O total é **53 testes** (um teste vetorial oficial opcional é pulado se o cache da época 0 não existir em `cache/`). O modo DEMO e o campo de limite de CPU do modo Python foram testados com a janela Tkinter em execução; o motor Python foi testado ponta a ponta contra um pool Stratum simulado localmente (incluindo `/stop` e limpeza da memória compartilhada).

## Limitações

- Não foi possível testar mineração real neste ambiente (macOS sem GPU NVIDIA/AMD e sem minerador nativo instalado). A lógica de comandos/parsers/RPC e a interface foram testadas; o teste final com GPU deve ser feito na sua máquina particular.
- O modo Python foi validado contra vetores oficiais do `cpp-kawpow` e contra um pool Stratum simulado local; não foi submetido nenhum share a um pool real (seria necessário esperar por um share, o que é impraticável em Python puro). O formato de submit segue o `kawpowminer` e o `kawpow-stratum-pool`.
- O modo Python não usa a GPU; o limite de 90% cobre CPU e memória, não VRAM/consumo da GPU. Para mineração real em NVIDIA, use o T-Rex ou lolMiner com o preset de temperatura/power limit.
- As APIs dos mineradores podem variar entre versões; se algum campo não for reconhecido, o app mostra `offline`/`0` sem travar.
- Rentabilidade varia com preço do RVN, dificuldade da rede e custo de energia; use a estimativa como referência, não como garantia.
# INDot
# INDot
# INDot
