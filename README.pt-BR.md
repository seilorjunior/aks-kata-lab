# aks-kata-lab: laboratório de isolamento Kata v2 no AKS

[English](README.md) | [Passo a passo em português](docs/walkthrough.pt-BR.md) | [Guia detalhado em inglês](docs/walkthrough.md)

[Testes offline](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml) | [Licença MIT](LICENSE)

Laboratório descartável com Azure Developer CLI (`azd`) para [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2), com exercícios PowerShell e Bash. **Kata v2 está em preview público; não é uma recomendação para produção.**

> Projeto comunitário independente, sem vínculo ou aval da Microsoft. Cria recursos com cobrança na sua assinatura. Use uma assinatura dedicada e fora de produção e faça a limpeza com `azd down`. Leia [SECURITY.md](SECURITY.md) antes de aprovar operações privilegiadas.

## O que você pode experimentar

Verifique a separação dos kernels e das áreas de trabalho, execute cinco ferramentas Python determinísticas em microVMs novas, acompanhe um ciclo de testes com falha/correção e compare inicializações frias/com template. As entradas são sintéticas; os cinco fluxos usam **nenhum LLM ou integração real**.

| Fluxo | Resultado nos dados de exemplo | Detalhes |
| --- | --- | --- |
| Conciliação de faturas | 1 quitada, 2 pagas a menos, 1 paga a mais; 2 exceções | [Guia PT](docs/walkthrough.pt-BR.md#os-cinco-fluxos), [exemplo EN](docs/walkthrough.md#example-1-invoice-reconciliation) |
| Triagem de incidentes | Checkout: 50% de erros 5xx, p95 de 2400 ms | [Guia PT](docs/walkthrough.pt-BR.md#os-cinco-fluxos), [exemplo EN](docs/walkthrough.md#example-2-incident-triage) |
| Análise de vendas | West +25%, east -25%; central sem base anterior | [Guia PT](docs/walkthrough.pt-BR.md#os-cinco-fluxos), [exemplo EN](docs/walkthrough.md#example-3-sales-analysis) |
| Roteamento de chamados | 5 sugestões por palavra-chave, com revisão humana | [Guia PT](docs/walkthrough.pt-BR.md#os-cinco-fluxos), [exemplo EN](docs/walkthrough.md#example-4-support-ticket-routing) |
| Revisão de configuração | 5 violações; `blocked`, `applied: false` | [Guia PT](docs/walkthrough.pt-BR.md#os-cinco-fluxos), [exemplo EN](docs/walkthrough.md#example-5-configuration-change-validation) |

É possível [executar os cinco fluxos localmente sem Azure](docs/walkthrough.md#run-the-same-tools-locally-no-azure-required), mas isso não demonstra isolamento Kata. A [demonstração de código](docs/walkthrough.md#optional-original-coding-warm-up) simula ferramentas de um agente, não um agente com LLM.

A [integração opcional com agentes Foundry](docs/experiments.md#foundry-prompt-agents) usa dois agentes de prompt em um projeto Foundry existente; o código gerado roda em pods Kata. Exige um modelo implantado e gera cobranças adicionais pelo modelo.

## Arquitetura e decisões

![Arquitetura: estação de trabalho, grupo dedicado, pools de sistema e Kata no AKS, microVMs e inicializador de template](docs/architecture.svg)

- `azd` e Bicep criam AKS Base SKU / nível Free, com Azure CNI Overlay e Cilium.
- Um nó Azure Linux de sistema `Standard_D2ads_v6` e um nó Kata dedicado com taint `Standard_D4ads_v6` por padrão (6 vCPUs de cota regional/família no total). O nó Kata mantém capacidade para o exercício de isolamento com três pods.
- Pods comuns usam o kernel do host; sessões Kata usam microVMs e áreas privadas em memória. A política do namespace bloqueia entrada/saída de rede.
- Workloads sem root, raiz somente leitura e sem tokens de service account. O inicializador opcional é um **DaemonSet privilegiado como root no host**.
- A API do lab é pública e sem restrição de IP por padrão. Autenticação e autorização continuam obrigatórias. Use essa configuração apenas em um lab descartável. O kubeconfig contém credenciais sensíveis. Um nó por pool não oferece alta disponibilidade. Kata não fornece autorização ou aprovação de aplicações.

[Arquitetura e escolhas completas (EN)](docs/walkthrough.md#architecture-and-decisions). Não use dados sensíveis nem versione `.azure/` ou `.lab/`.

## Pré-requisitos

- Azure CLI **2.80.0+**, [azd](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd) e `kubectl` com diferença máxima de uma versão minor do servidor.
- Windows: PowerShell 7.2+ e Python 3.10+. Linux/macOS/WSL: Bash 3.2+, `jq` 1.6+, Python 3.10+.
- Permissões para registrar preview/providers, criar AKS/identidades e apagar o grupo dedicado; cota regional/família para os dois nós.
- Kubernetes **1.34+**, registro de `KataVMIsolationV2Preview` **antes** de criar o pool Azure Linux Kata, imagem de nó **202611.13.0+** e VM AMD64 Gen2 com virtualização aninhada. Sem Arm64, FIPS, Trusted Launch ou NAP.

Requisitos conferidos em **2026-12-04**. Confira novamente a [configuração oficial](https://learn.microsoft.com/azure/aks/use-pod-sandboxing?pivots=kata-vm-isolation-v2-preview), [limitações](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing) e [rollout de imagens](https://releases.aks.azure.com/AzureLinux). Cota não garante capacidade. [Pré-requisitos PT](docs/walkthrough.pt-BR.md#pré-requisitos) e [detalhes EN](docs/walkthrough.md#prerequisites).

## Início rápido (cria recursos com cobrança)

Execute na raiz do repositório. [lab.config.json](lab.config.json) fornece nomes e tamanhos padrão; altere os nomes se já estiverem em uso e mantenha namespace/pool se não ajustar os manifests. Para restringir a API por IP, defina `AllowUnrestrictedApiServer` como `false` e preencha `ApiServerAuthorizedIpRanges` com CIDR(s) IPv4 público(s), por exemplo `["203.0.113.10/32"]`; `["auto"]` limita o acesso ao IPv4 público detectado nesta máquina por consulta a `api.ipify.org`. Use um ambiente azd por workspace. **Se já existe um ambiente, selecione-o em vez de criar outro.**

PowerShell:

```powershell
az login
azd auth login
az account list -o table
# Selecione a assinatura pretendida e utilizável:
az account set --subscription '<id da assinatura>'
azd env new kata-lab
azd env set AZURE_SUBSCRIPTION_ID '<mesmo id da assinatura>'
azd env set AZURE_LOCATION eastus2  # escolha uma região com rollout e capacidade
.\scripts\ps1\lab.ps1 -Action Doctor
azd up
.\scripts\ps1\lab.ps1 -Action Smoke
.\scripts\ps1\lab.ps1 -Action Dashboard
azd down
```

Bash:

```bash
az login
azd auth login
az account list -o table
az account set --subscription '<id da assinatura>'
azd env new kata-lab
azd env set AZURE_SUBSCRIPTION_ID '<mesmo id da assinatura>'
azd env set AZURE_LOCATION eastus2  # escolha uma região com rollout e capacidade
bash scripts/bash/lab.sh doctor
azd up
bash scripts/bash/lab.sh smoke
bash scripts/bash/lab.sh dashboard
azd down
```

Se um comando falhar, pare e investigue antes de continuar. `eastus2` é um ponto de partida, não garantia de disponibilidade. Defina assinatura/região antes de provisionar. `Doctor` (um preflight somente leitura com linhas PASS/WARN/FAIL para ferramentas, CLI, Kubernetes, tamanho de VM, cota de vCPU, registro do preview e exposição da API) não reserva capacidade; uma falha de implantação pode deixar recursos com cobrança. Não misture ferramentas/kubeconfigs do Windows com WSL; no Windows, use `python` se `python3` for o atalho da Microsoft Store.

Para uma prévia ARM com os mesmos valores preparados, use `.\scripts\ps1\lab.ps1 -Action Preview` ou `bash scripts/bash/lab.sh preview` em vez de `azd provision --preview` diretamente. A preparação pede aprovação e pode registrar o recurso de preview e gravar estado local; **não é somente leitura**, embora a prévia ARM não crie recursos.

O `Smoke` executa isolamento, cinco verificações dos dados de exemplo, correção de código, política do sandbox e benchmark. Termina em `SMOKE PASSED` ou `SMOKE FAILED`; logs em `results/smoke-<timestamp>/`. **Não** inicializa o template sem `-IncludeTemplate` / `--include-template`. Meça o frio primeiro: remover o inicializador não restaura partidas frias.

Para contexto, erros ou retomadas, veja [início rápido PT](docs/walkthrough.pt-BR.md#teste-rápido-um-comando), [implantação/recuperação EN](docs/walkthrough.md#2-deploy-costs-money) e [guia de 10 minutos EN](docs/10-minute-start.md).

## Comandos e evidências

| Objetivo | PowerShell | Bash |
| --- | --- | --- |
| Status e lembrete de cobrança | `.\scripts\ps1\lab.ps1 -Action Status` | `bash scripts/bash/lab.sh status` |
| Encontrar assinatura utilizável | `.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'` | `bash scripts/bash/lab.sh subscriptions --filter 'dev'` |
| Conferir os cinco fluxos | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Check` | `bash scripts/bash/lab.sh run-scenarios --check` |
| Benchmark (`auto`) | `.\scripts\ps1\lab.ps1 -Action Benchmark` | `bash scripts/bash/lab.sh benchmark` |
| Benchmark pareado (pools com cobrança, template privilegiado) | `.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30` | `bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30` |
| Comparação de isolamento entre pods (opt-in) | `.\scripts\ps1\lab.ps1 -Action IsolationBoundaries` | `bash scripts/bash/lab.sh isolation-boundaries` |
| Recuperação de falhas limitadas em pods (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe` | `bash scripts/bash/lab.sh failure-recovery --recovery safe` |
| Testes offline (sem Azure) | `.\scripts\ps1\test-offline.ps1` | `bash scripts/bash/test-offline.sh` |

[Ações/opções PT](docs/walkthrough.pt-BR.md#estrutura-dos-scripts-e-equivalentes-em-bash), [tabela completa EN](docs/walkthrough.md#script-layout-and-bash-equivalents), [inspeção de entradas/relatórios EN](docs/walkthrough.md#inputs-and-evidence) e [escopo da validação offline EN](docs/walkthrough.md#validation-status).

### Dashboard

O comando do início rápido gera `results/dashboard.html` com os resultados locais mais recentes, sem Azure ou requisições externas. Ausência de dados fica explícita. [Detalhes e captura de referência (EN)](docs/walkthrough.md#dashboard).

## Custo e limpeza

Preços públicos Linux sob demanda em **2026-12-08**, `eastus2`: US$ 0,114/hora para `Standard_D2ads_v6` e US$ 0,228/hora para `Standard_D4ads_v6`, totalizando **US$ 0,342/hora** nos dois nós padrão, só computação. Discos, balanceador, IP público e saída de rede cobram à parte. Preços e disponibilidade variam. Consulte a [calculadora](https://azure.microsoft.com/pricing/calculator/).

`Stop` pausa a computação; discos/IP continuam cobrando. `azd down` apaga **todo o grupo dedicado**, após verificar propriedade/ambiente e pedir aprovação. Não inclua recursos de terceiros. Se houver interrupção, confira a exclusão e mantenha o estado de recuperação até confirmar. Registro de preview e resultados locais permanecem. [Limpeza PT](docs/walkthrough.pt-BR.md#7-limpar), [recuperação EN](docs/walkthrough.md#7-clean-up), [stop/start e orçamento EN](docs/experiments.md).

## Limitações e resultados de referência

Evidências de **um cluster em 2026-12-04**: `eastus2`, Kubernetes 1.37, imagem `202611.13.0`, dois nós `Standard_D4ads_v6`.

| Área | Evidência e limite |
| --- | --- |
| Execução | PowerShell de ponta a ponta; smoke Bash real via Git Bash no Windows. Execução real em Linux/macOS nativos não verificada; testes offline usam mocks. |
| Inicialização | Medianas frias históricas **1,0 s e 2,0 s**; template **1,0 s**, resolução de ~1 s. Ganho **não distinguível**. Medem Pod Ready, não prontidão da aplicação; os 42%/29% do artigo não foram reproduzidos. |
| Isolamento/política | Separação demonstrada, não resistência a exploits. 9/9 verificações obrigatórias passaram; `sizeLimit` não foi imposto na escrita do guest (160 MiB escritos além de 128 MiB). |
| Modelos | AgentLoop separa `correctness`, `containment` e `model_refusal`. Ignorar uma injeção é `NOT-EXERCISED`; stdout gerado não prova contenção de um modelo real (`UNVERIFIED`). Nem o provedor compatível com OpenAI nem o Foundry foram validados com um modelo real. |
| CI real | Workflow manual com aprovação; bloqueado até a transferência para uma organização, a configuração do runner de egresso fixo e restrito e o OIDC do Azure. Ainda não foi executado no GitHub. |

[Resultados detalhados PT](docs/walkthrough.pt-BR.md#experimentos-e-resultados-um-cluster-de-referência). Consulte [experimentos](docs/experiments.md) para medições pareadas frio/template com prontidão da aplicação, avaliação separada do modelo e recuperação opcional de falhas; [CI real](docs/live-ci.md) para recursos exclusivos por execução e limpeza. Essas adições não ampliam a afirmação histórica de validação real; os comandos finais e suas evidências ficam nesses guias.

## Documentação

- [Passo a passo PT](docs/walkthrough.pt-BR.md) e [guia detalhado EN](docs/walkthrough.md): instruções preservadas dos READMEs originais.
- [Início de 10 minutos](docs/10-minute-start.md), [árvore de diagnóstico](docs/troubleshooting.md), [problemas conhecidos](docs/known-issues.md), [FAQ](docs/faq.md), [histórico de mudanças](CHANGELOG.md) (EN).
- [Experimentos](docs/experiments.md): métodos, comandos, resultados e limites (EN).
- [Compatibilidade Kata](docs/kata-compatibility.md): observações por versão e áreas não verificadas (EN).
- [CI real](docs/live-ci.md): execução manual no Azure e aprovações (EN).
- [Preview watch](docs/preview-watch.md): mudanças de disponibilidade e reverificação (EN).
- [Segurança](SECURITY.md), [contribuição](CONTRIBUTING.md), [licença MIT](LICENSE).
