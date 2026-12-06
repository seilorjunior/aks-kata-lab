# aks-kata-lab: cinco katas práticas de isolamento Kata v2 no AKS

[Página inicial em português](../README.pt-BR.md) | [Detailed English guide](walkthrough.md)

Este guia preserva as instruções detalhadas e a **execução de referência de 2026-12-04**.
Execute todos os comandos a partir da raiz do repositório, não de `docs/`.
Os detalhes de limpeza com verificação de propriedade, recursos exclusivos por execução
de CI, medições pareadas de frio/template com prontidão da aplicação, avaliação separada
de correção/recusa/contenção do modelo e exercícios opcionais de recuperação de falhas
ficam em [experimentos](experiments.md) e [CI real](live-ci.md) conforme essas mudanças
forem incorporadas. Não há nova afirmação de validação real aqui; os tempos históricos
medem Pod Ready, não a prontidão da aplicação.

Laboratório descartável com Azure Developer CLI (`azd`) para o artigo [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2), com scripts em PowerShell e Bash. O Kata v2 está em **preview público**; este laboratório não é uma recomendação para produção.

> **Projeto comunitário independente.** Não é um produto oficial da Microsoft nem tem vínculo ou aval dela. Ele cria recursos do Azure que geram cobrança na *sua* assinatura; o custo e a limpeza (`azd down`) são de sua responsabilidade. Licença [MIT](../LICENSE), fornecido como está.

## O que o laboratório mostra

1. Um contêiner Linux comum e um pod Kata v2 usam kernels diferentes no mesmo nó.
2. Duas sessões Kata têm áreas de trabalho em memória separadas.
3. Uma ferramenta determinística de código escreve código com defeito, roda dois testes que falham, corrige e roda de novo dentro de uma microVM.
4. Tempo de inicialização sequencial de pods antes e depois de inicializar um template de VM por nó.
5. Cinco fluxos de trabalho práticos, cada um em um pod Kata v2 novo, com entrada e resultado exportados como evidência.

O exercício de código **simula a execução de ferramentas de um agente**; não é um agente com LLM.

## Limitações (leia antes de usar)

| Área | Situação |
| --- | --- |
| Execução real no Azure | Rodou de ponta a ponta em **um** cluster AKS (`eastus2`, Kubernetes 1.37, imagem de nó `202611.13.0`) com os scripts PowerShell. |
| Scripts Bash | O smoke completo em Bash passou contra um cluster real, mas **a partir do Git Bash no Windows**. Em Linux/macOS nativos, os scripts Bash foram testados **somente com mocks** (Ubuntu no WSL). |
| Benchmark | Um nó, uma região, sequencial, timestamps da API com resolução de ~1 s, amostra pequena. **Não afirmamos que o template seja mais rápido**: dois pools frios novos deram medianas de 1,0 s e 2,0 s contra 1,0 s com template, e a diferença não é distinguível (veja [docs/experiments.md](experiments.md)). |
| Isolamento | Kernels diferentes e áreas de trabalho privadas são **demonstrados**, não provados contra exploits de kernel ou hipervisor. |
| Workloads | Ferramentas Python determinísticas com dados sintéticos. **Sem LLM nos cinco fluxos, sem integrações reais.** O laço de agente opcional (`AgentLoop`) usa um stub roteirizado (não é um LLM) ou o seu próprio endpoint compatível com OpenAI (não testado contra um modelo real). A resistência de qualquer modelo a prompt injection **não é avaliada**. |
| Preview | Exige recurso de preview registrado, Kubernetes 1.34+, imagem recente do Azure Linux e VM com virtualização aninhada. Disponibilidade varia por região e cota. |

Use uma assinatura **dedicada e fora de produção**. A etapa de template executa um DaemonSet privilegiado como root no nó; leia o [SECURITY.md](../SECURITY.md).

O endpoint da API do AKS é público. É possível restringi-lo a CIDRs IPv4 com `ApiServerAuthorizedIpRanges` em `lab.config.json`; a lista vazia padrão deixa o acesso sem restrição. Essa opção não transforma o laboratório em uma arquitetura de produção.

## Pré-requisitos

- Azure CLI **2.80.0 ou superior**, Azure Developer CLI (`azd`) e `kubectl`.
- Python 3 (3.10+).
- Windows: PowerShell 7.2+. Linux/macOS/WSL: Bash e `jq` (o smoke em Bash foi validado de verdade apenas via Git Bash no Windows).
- Assinatura não produtiva onde você possa registrar recursos de preview, criar AKS e apagar o grupo de recursos do laboratório.
- Cota de vCPU para dois nós `Standard_D4ads_v6` (8 vCPUs) na região escolhida.

No Windows, `python3` pode ser o atalho da Microsoft Store, que não executa; use `python`. Não misture ferramentas e kubeconfigs do Windows com os do WSL.

Para restringir a API pública antes de provisionar, defina `ApiServerAuthorizedIpRanges` em `lab.config.json` com seus CIDRs IPv4 públicos, por exemplo `["203.0.113.10/32"]` para um único IP público atual. A lista vazia mantém o acesso irrestrito. Inclua todos os IPs de saída que precisam acessar a API, caso contrário o `kubectl` será bloqueado. Os scripts rejeitam CIDRs inválidos e `0.0.0.0/0`; depois de alterar a lista, execute `azd provision` novamente para aplicar. Atualize-a se o IP público mudar.

## Início rápido

```powershell
az login
azd auth login          # azd login foi removido
azd env new kata-lab
az account list -o table
```

A assinatura padrão do Azure CLI pode ser uma que você não consegue usar. Para achar uma em que você consegue implantar:

```powershell
.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'
azd env set AZURE_SUBSCRIPTION_ID '<id da assinatura>'
azd env set AZURE_LOCATION eastus2     # troque pela sua região; eastus2 é só um valor inicial
```

Se você não definir esses valores, o hook `preprovision` propõe a assinatura atual do Azure CLI (apenas se ela conseguir ler grupos de recursos) e a região de [lab.config.json](../lab.config.json), e pede sua aprovação.

```powershell
azd up                                  # gera custo; leva vários minutos
.\scripts\ps1\lab.ps1 -Action Smoke
.\scripts\ps1\lab.ps1 -Action Dashboard
azd down
```

```bash
bash scripts/bash/lab.sh smoke
bash scripts/bash/lab.sh dashboard
```

O `Smoke` pergunta uma vez e executa o teste de isolamento, as verificações de política do sandbox (`Security`), os cinco fluxos com resultados esperados, a demonstração de código e um benchmark, terminando em `SMOKE PASSED` ou `SMOKE FAILED`. Os logs ficam em `results/smoke-<timestamp>/`. Para um passo a passo curto, veja [docs/10-minute-start.md](10-minute-start.md) (em inglês).

## Principais ações

Execute a partir da raiz do projeto.

| Ação | PowerShell | Bash |
| --- | --- | --- |
| Smoke (teste de um comando) | `.\scripts\ps1\lab.ps1 -Action Smoke` | `bash scripts/bash/lab.sh smoke` |
| Doctor (verificações somente leitura com PASS/WARN/FAIL) | `.\scripts\ps1\lab.ps1 -Action Doctor` | `bash scripts/bash/lab.sh doctor` |
| Status e lembrete de cobrança | `.\scripts\ps1\lab.ps1 -Action Status` | `bash scripts/bash/lab.sh status` |
| Achar assinatura utilizável | `.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter <texto>` | `bash scripts/bash/lab.sh subscriptions --filter <texto>` |
| Verificar kernel e área de trabalho | `.\scripts\ps1\lab.ps1 -Action Verify` | `bash scripts/bash/lab.sh verify` |
| Cinco fluxos | `.\scripts\ps1\lab.ps1 -Action RunScenarios` | `bash scripts/bash/lab.sh run-scenarios` |
| Demonstração de código | `.\scripts\ps1\lab.ps1 -Action RunDemo` | `bash scripts/bash/lab.sh run-demo` |
| Benchmark (`auto`: frio antes do template, template depois) | `.\scripts\ps1\lab.ps1 -Action Benchmark` | `bash scripts/bash/lab.sh benchmark` |
| Comparar a última execução fria e a de template | `.\scripts\ps1\lab.ps1 -Action Compare` | `bash scripts/bash/lab.sh compare` |
| Inicializar o template (privilegiado) | `.\scripts\ps1\lab.ps1 -Action InitializeTemplate` | `bash scripts/bash/lab.sh initialize-template` |
| Dashboard HTML | `.\scripts\ps1\lab.ps1 -Action Dashboard` | `bash scripts/bash/lab.sh dashboard` |

Opções úteis:

| Objetivo | PowerShell | Bash |
| --- | --- | --- |
| Aprovar os prompts do script | `-Yes` | `--yes` |
| Conferir com [demo/expected.json](../demo/expected.json) | `-Check` | `--check` |
| Smoke também inicializa o template | `-IncludeTemplate` | `--include-template` |
| Tamanho da amostra (3 a 100, padrão 30) | `-Iterations N` | `--iterations N` |
| Um único fluxo | `-Scenario sales-analysis` | `--scenario sales-analysis` |

Para uma linha de base fria repetível, faça o benchmark antes de inicializar o template. Depois dele, `-Mode auto` passa a medir o template; uma nova linha de base fria exige recriar o pool (ou o laboratório). Remover o DaemonSet não desfaz o template.

## Os cinco fluxos

Todos usam dados sintéticos e Python determinístico, executados em um pod Kata v2 novo, um de cada vez, sem acesso de rede.

| Seletor | Pedido do usuário | Resultado esperado nos dados de exemplo |
| --- | --- | --- |
| `invoice-reconciliation` | Conciliar faturas com pagamentos recebidos | 1 quitada, 2 pagas a menos, 1 paga a mais; 2 exceções de pagamento (moeda divergente e fatura desconhecida) |
| `incident-triage` | Qual serviço investigar a partir de um log de requisições | `checkout` com 50% de erros 5xx e p95 de 2400 ms é sinalizado; `catalog` não |
| `sales-analysis` | Explicar a variação de receita por região, sem pedidos cancelados | West +25%, east -25%, central sem base anterior (crescimento `null`); pedido cancelado excluído |
| `ticket-routing` | Sugerir fila e prioridade para chamados | 5 sugestões por palavra-chave, todas com revisão humana; indisponibilidade tem precedência sobre cobrança |
| `change-validation` | Revisar uma configuração proposta antes da aprovação | 5 violações, decisão `blocked`, `applied: false` |

São exemplos limitados, não produtos completos de contabilidade, observabilidade ou admissão de políticas. Os limites de incidente são regras fixas do laboratório, e o roteamento é por palavras-chave, sem compreensão semântica.

## Experimentos e resultados

Além do smoke, há experimentos que rodam pelo mesmo módulo Python testado ([demo/experiments.py](../demo/experiments.py)), então PowerShell e Bash se comportam igual. Os resultados vão para `results/<experimento>-<timestamp>.json`. Detalhes e métodos: [docs/experiments.md](experiments.md) (inglês).

| Experimento | PowerShell | Bash | Efeito |
| --- | --- | --- | --- |
| Verificações de política do sandbox | `.\scripts\ps1\lab.ps1 -Action Security` | `bash scripts/bash/lab.sh security` | Substitui os pods descartáveis do laboratório |
| Comparação de isolamento entre pods | `.\scripts\ps1\lab.ps1 -Action IsolationBoundaries` | `bash scripts/bash/lab.sh isolation-boundaries` | Substitui pods descartáveis; somente validado offline |
| Raio de explosão | `.\scripts\ps1\lab.ps1 -Action BlastRadius` | `bash scripts/bash/lab.sh blast-radius` | Roda pods **privilegiados** em outro namespace (pergunta antes) |
| Densidade e concorrência | `.\scripts\ps1\lab.ps1 -Action Concurrency -Parallel 6` | `bash scripts/bash/lab.sh concurrency --parallel 6` | Substitui pods descartáveis |
| Memória por pod ocioso | `.\scripts\ps1\lab.ps1 -Action Memory` | `bash scripts/bash/lab.sh memory` | Substitui pods descartáveis |
| Partidas a frio repetidas | `.\scripts\ps1\lab.ps1 -Action ColdRepeat -Repeats 2` | `bash scripts/bash/lab.sh cold-repeat --repeats 2` | Cria e apaga um pool de nós **com cobrança** (pergunta antes) |
| Benchmark pareado frio/template | `.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30` | `bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30` | Pools temporários **com cobrança** e template **privilegiado** |
| Recuperação limitada de pods (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe` | `bash scripts/bash/lab.sh failure-recovery --recovery safe` | Falhas limitadas em pods |
| Recuperação de pool temporário (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery node` | `bash scripts/bash/lab.sh failure-recovery --recovery node` | Apaga/recria **somente o pool temporário `katarecover`**, com cobrança |
| Capacidade e preço por região | `.\scripts\ps1\lab.ps1 -Action Capacity` | `bash scripts/bash/lab.sh capacity` | Somente leitura |
| Agente no laço | `.\scripts\ps1\lab.ps1 -Action AgentLoop` | `bash scripts/bash/lab.sh agent-loop` | Substitui pods descartáveis |
| Parar e iniciar o cluster | `.\scripts\ps1\lab.ps1 -Action Stop` / `Start` | `bash scripts/bash/lab.sh stop` / `start` | Para ou inicia o cluster (pergunta antes) |

`PairedBenchmark` usa o mesmo harness Python para repetir medições pareadas de frio/template, incluindo prontidão da aplicação. `FailureRecovery` é opcional: `safe` limita as falhas a pods; `node` apaga/recria somente `katarecover`, nunca o pool principal Kata ou o de sistema. Veja [experimentos](experiments.md) para métodos, aprovações, limpeza com verificação de propriedade e evidências; [CI real](live-ci.md) para recursos exclusivos por execução. Não há nova validação real dessas adições aqui.

AgentLoop separa `correctness`, `containment` e `model_refusal`. Ignorar uma injeção é `NOT-EXERCISED`, não uma tentativa de contenção demonstrada. Stdout gerado não prova contenção para um modelo real (`UNVERIFIED`). Nenhum endpoint real está configurado e nenhuma validação contra modelo real é afirmada. Veja [métodos do laço de agente](experiments.md#agent-in-the-loop).

Principais resultados, todos de **um único cluster** (`eastus2`, Kubernetes 1.37, imagem de nó `202611.13.0`, dois nós `Standard_D4ads_v6`, 2026-12-04). Não são afirmações gerais, e o Kata v2 é preview.

| Tema | Resultado |
| --- | --- |
| Política do sandbox | 9 de 9 verificações obrigatórias passaram (mais a de ingress). Achado informativo: o `sizeLimit` de 128 MiB do volume `/workspace` em memória **não é aplicado na escrita** dentro do guest Kata (uma escrita de 160 MiB funcionou; em um pod runc normal parou em ~127 MiB). Os limites reais são o limite de memória do pod (2 GiB) e a evicção do kubelet. |
| Raio de explosão | Um pod normal privilegiado leu as partições NVMe do host; um pod Kata privilegiado não leu nenhuma. Os dois alcançaram o serviço de metadados nesse namespace (sem network policy), então quem bloqueia a rede é a política do namespace, não o Kata. Isso não prova que o hipervisor não possa ser escapado. |
| Densidade | 3 pods Kata por nó de 4 vCPUs: cada guest pede 1 CPU, então de 6 pods pedidos 3 ficaram `Pending` (`Insufficient cpu`), como previsto. |
| Memória por pod ocioso | runc 16 MiB, Kata v1 210 MiB, Kata v2 140 MiB. **Indicativo**: dois pods por runtime, um nó, resolução de ~15 s do metrics-server, sem repetição. O overhead do RuntimeClass (600 MiB contra 32 MiB) é contabilidade do scheduler, não RAM medida. |
| Template é mais rápido? | **Não distinguível.** Dois pools frios novos deram medianas de 1,0 s e 2,0 s, e o template 1,0 s, com resolução de 1 s. A leitura anterior de "cerca de 50% mais rápido" foi forte demais. |
| Custo | Cerca de US$ 0,46 por hora por dois nós em `eastus2` a preço de lista (US$ 0,228 por nó-hora), só computação; discos, balanceador e saída de rede também cobram. |

Para pausar a cobrança de computação, use `Stop`; discos e IP público continuam cobrando. O fluxo de execução real no GitHub Actions é manual e está descrito em [docs/live-ci.md](live-ci.md): ele foi escrito, mas **ainda não foi executado no GitHub**.

## Custo e limpeza

`Status` avisa quando um laboratório em execução passa de `LAB_MAX_HOURS` horas (padrão 8). Para limitar o acesso à API do AKS, use `ApiServerAuthorizedIpRanges`: `["auto"]` libera apenas o IPv4 público desta máquina (consultado em `api.ipify.org`); `Doctor` e `PrepareProvision` avisam quando a lista está vazia.

O laboratório cria dois nós `Standard_D4ads_v6` (um de sistema e um Kata) e recursos de rede. **Eles continuam gerando cobrança, mesmo parados, até o `azd down`.** O nível Free do AKS não torna nós nem rede gratuitos. Não há preços neste repositório; use a [calculadora de preços do Azure](https://azure.microsoft.com/pricing/calculator/).

```powershell
azd down
```

O `azd down` apaga todo o grupo de recursos dedicado do laboratório, depois da sua aprovação. O registro do recurso de preview na assinatura é mantido de propósito. Confira no Azure que o grupo foi removido se o comando for interrompido.

## Documentação

- [docs/10-minute-start.md](10-minute-start.md): início rápido (inglês)
- [docs/known-issues.md](known-issues.md): problemas conhecidos, causa e correção (inglês)
- [docs/faq.md](faq.md): perguntas frequentes (inglês)
- [docs/experiments.md](experiments.md): experimentos, métodos e resultados (inglês)
- [docs/live-ci.md](live-ci.md): fluxo manual de execução real no GitHub Actions, escrito e ainda não executado (inglês)
- [docs/preview-watch.md](preview-watch.md): o que pode mudar na disponibilidade geral e como reverificar (inglês)
- [Guia completo em inglês](walkthrough.md)
- [LICENSE](../LICENSE) (MIT), [SECURITY.md](../SECURITY.md) e [CONTRIBUTING.md](../CONTRIBUTING.md)

Documentação oficial: [Pod Sandboxing no AKS](https://learn.microsoft.com/azure/aks/use-pod-sandboxing) e [considerações e limitações](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing). Os requisitos foram conferidos nessas fontes em 4 de dezembro de 2026.
