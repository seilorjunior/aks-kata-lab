# aks-kata-lab: cinco katas práticas de isolamento Kata v2 no AKS

[Página inicial em português](../README.pt-BR.md) | [Detailed English guide](walkthrough.md)

Este guia preserva as instruções detalhadas e a **execução de referência de 2026-12-04**.
Execute todos os comandos a partir da raiz do repositório, não de `docs/`.
Os detalhes de limpeza com verificação de propriedade, recursos exclusivos por execução
de CI, medições pareadas de frio/template com prontidão da aplicação, avaliação separada
de correção/recusa/contenção do modelo e exercícios opcionais de recuperação de falhas
ficam em [experimentos](experiments.md) e [CI real](live-ci.md) conforme essas mudanças
forem incorporadas. Não há nova afirmação de validação real aqui; os tempos históricos
abaixo medem Pod Ready, não a prontidão da aplicação.

[![Offline tests](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml/badge.svg)](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)

Laboratório descartável com Azure Developer CLI (`azd`) para o artigo [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2), com exercícios em PowerShell e em Bash nativo.
O Kata v2 está em **preview público**; este laboratório não é uma recomendação para produção.

> **Projeto comunitário independente.** Não é um produto oficial da Microsoft nem tem vínculo ou aval dela. Ele aponta para o artigo acima, sem copiá-lo. Cria recursos do Azure que geram cobrança na *sua* assinatura; o custo e a limpeza (`azd down`) são de sua responsabilidade. Licença [MIT](../LICENSE), fornecido como está.

## Situação e limitações (leia antes de usar)

| Área | Situação |
| --- | --- |
| Execução real no Azure | Rodou de ponta a ponta em **um** cluster AKS (`eastus2`, Kubernetes 1.37, imagem de nó `202611.13.0`): implantação, teste de isolamento, os cinco fluxos, demonstração de código, benchmarks, verificações de segurança, raio de explosão, densidade, memória, partidas a frio repetidas, capacidade, laço de agente, status, assinaturas e dashboard. |
| Scripts Bash | O smoke completo em Bash passou contra esse **cluster real**, mas **a partir do Git Bash no Windows** (com um `jq.exe` temporário, um shim de `python3` e `MSYS2_ARG_CONV_EXCL=/workspace`). Ele encontrou e corrigiu um bug real (CRLF vindo de um `jq` do Windows). Execuções nativas em Linux e macOS são cobertas apenas por mocks (Ubuntu no WSL e GitHub Actions). |
| CI | Um workflow do GitHub Actions executa as suítes offline (Python, PowerShell, Bash, build do Bicep) no Windows e no Ubuntu; a primeira execução passou. Essas suítes usam mocks e não contatam nenhum recurso do Azure. Veja o selo acima para o estado atual. |
| Benchmark | Um nó, uma região, cache de imagem aquecido, sequencial, timestamps da API com resolução de ~1 s. **Dois pools frios novos deram medianas de 1,0 s e 2,0 s, e a execução com template 1,0 s, então um ganho do template não é distinguível da variação entre pools nestes dados.** Os números de 42% e 29% do artigo são específicos da carga de trabalho e não foram reproduzidos aqui. |
| Isolamento | Kernels diferentes e áreas de trabalho privadas são **demonstrados**, não provados contra exploits de kernel ou hipervisor. Um pod normal privilegiado leu as partições de disco do host; um pod Kata privilegiado não (veja [experimentos](experiments.md)). |
| Workloads | Ferramentas Python determinísticas com dados sintéticos. **Sem LLM, sem integrações reais.** O [laço de agente](experiments.md#agent-in-the-loop) opcional executa código gerado em uma microVM usando um stub roteirizado (não é um LLM) ou o seu próprio endpoint (não testado contra um modelo real). |
| Preview | O Kata v2 exige recurso de preview registrado, Kubernetes 1.34+, imagem recente de nó Azure Linux e um tamanho de VM com suporte a virtualização aninhada. Disponibilidade varia por região e cota. |

Use uma assinatura **dedicada e fora de produção**. A etapa de template executa um DaemonSet privilegiado como root no nó; leia o [SECURITY.md](../SECURITY.md).

## O que você vai demonstrar

1. Um contêiner Linux comum e um pod Kata v2 usam kernels diferentes no mesmo nó.
2. Duas sessões Kata têm áreas de trabalho em memória separadas.
3. Uma ferramenta determinística de código escreve código com defeito, roda dois testes que falham, corrige e roda de novo com sucesso dentro de uma microVM.
4. Tempo de inicialização sequencial de pods antes e depois de inicializar um template de VM por nó.
5. Cinco fluxos de trabalho práticos de negócio/operações, cada um executado em um pod Kata v2 novo, com entrada e resultado exportados como evidência.

O exercício de código **simula a execução de ferramentas de um agente**; não é um agente com LLM. Não são necessários deployment de modelo, chave de API, GPU, repositório externo nem download de dependências dentro do sandbox. Agent Sandbox, Pod Snapshot e restauração de sessão pertencem a exercícios posteriores e foram deliberadamente excluídos.

**Diferente do artigo:** em vez de parar em um exemplo de agente de código hospedado ou em medições de inicialização, este laboratório implementa cinco fluxos de ferramentas funcionais: conciliação financeira, triagem de incidentes, análise de vendas, roteamento de suporte e revisão de configuração. Eles realmente processam entradas e produzem decisões/evidências, mas usam **dados sintéticos e Python determinístico, não integrações reais nem um modelo de IA autônomo**. O Kata fornece a fronteira de execução; os algoritmos de processamento também rodam localmente.

### Catálogo de exemplos

- [Conciliação de faturas](#exemplo-1-conciliação-de-faturas): pagamentos parciais, saldos em aberto e exceções de pagamento.
- [Triagem de incidentes](#exemplo-2-triagem-de-incidentes): taxas de erro por serviço, latência e evidências por requisição.
- [Análise de vendas](#exemplo-3-análise-de-vendas): variações de receita, pedidos cancelados e bases anteriores ausentes.
- [Roteamento de chamados de suporte](#exemplo-4-roteamento-de-chamados-de-suporte): sugestões explicáveis de fila e prioridade.
- [Validação de mudança de configuração](#exemplo-5-validação-de-mudança-de-configuração): bloquear uma proposta fora da conformidade sem aplicá-la.
- [Aquecimento de código](#opcional-aquecimento-original-de-código): demonstrar um ciclo de teste com falha e correção.
- [Isolamento de kernel/área de trabalho](#3-verificar-o-isolamento) e [medições de inicialização frio/template](#5-capturar-primeiro-a-linha-de-base-fria).
- [Teste de smoke com um comando](#teste-rápido-um-comando): isolamento, os cinco fluxos com resultados esperados embutidos, a demonstração de código e um benchmark, terminando em uma única tabela PASS/FAIL.

## Arquitetura e decisões

![Arquitetura do laboratório Kata v2: estação de trabalho, assinatura do Azure, grupo de recursos, plano de controle do AKS, pools de sistema e Kata, namespace do sandbox, microVMs, DaemonSet de template e ciclo de vida](architecture.svg)

O código-fonte do diagrama é [docs/architecture.svg](architecture.svg) (SVG puro, editável à mão); o dashboard incorpora o mesmo desenho. Versão em texto:

```text
Your terminal (azd + Bicep, Azure CLI hooks + kubectl)
  |
  +-- Dedicated resource group
       +-- AKS Base SKU / Free tier, Azure CNI Overlay + Cilium
            +-- system pool: 1 Azure Linux node
            +-- kata pool:   1 Azure Linux node, KataVmIsolation
                 +-- normal container (host kernel, comparison only)
                 +-- Kata v2 microVM -> session A
                 +-- Kata v2 microVM -> session B
```

Tamanho de VM padrão: `Standard_D4ads_v6` para os dois nós (8 vCPUs regionais/da família no total). O pool Kata tem um taint `NoSchedule` dedicado. Somente os pods do laboratório correspondentes e o inicializador explicitamente autorizado o toleram.

**Dia 0:** AKS Base SKU com pools gerenciados manualmente, não Automatic/NAP, porque o v2 não suporta NAP. O Azure CNI Overlay economiza endereços da VNet; o Cilium aplica a política de ingress/egress com negação total do laboratório. O endpoint da API continua público. O provisionamento exige CIDRs IPv4 em `ApiServerAuthorizedIpRanges`, a menos que você defina explicitamente `AllowUnrestrictedApiServer` como `true` (ou `LAB_ALLOW_UNRESTRICTED_API_SERVER=1` para uma execução). Não use dados sensíveis; a lista de permissões não é uma fronteira de segurança de produção.

**Concessões só para laboratório:** um nó por pool, sem garantia de zona de disponibilidade/SLA e sem complementos pagos de observabilidade. Isso minimiza a estrutura, mas não é um modelo de alta disponibilidade nem de produção. O acesso ao cluster usa o kubeconfig gerado pelo laboratório (que contém credenciais sensíveis); ele não sobrescreve o seu kubeconfig padrão. O acesso ao cluster somente com Entra não está configurado. OIDC e workload identity estão habilitados para extensões futuras, mas este exercício não usa credenciais do Azure nem tokens de service account dentro dos pods.

**Dia 1:** política de namespace, contêineres de carga sem root e com sistema de arquivos somente leitura, áreas de trabalho em memória limitadas, inicialização do template e medição. O inicializador é uma exceção deliberada: roda privilegiado como root do host em `kube-system`, apenas no pool dedicado. Revise-o antes de conceder aprovação. O Kata sozinho não fornece autorização de aplicação, aprovações, política de auditoria nem execução irrestrita segura.

## Pré-requisitos

- [Azure Developer CLI (`azd`)](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd), Azure CLI **2.80.0+** e `kubectl`.
- Windows: PowerShell 7.2+. Linux/macOS/WSL: Bash 3.2+, `jq` 1.6+ e Python 3.10+; o PowerShell não é necessário para o fluxo em Bash.
- Tanto `azd auth login` quanto `az login`: o provisionamento com Bicep usa a autenticação do azd; o registro do preview e os hooks de configuração do Kubernetes usam a autenticação do Azure CLI.
- Uma versão do `kubectl` dentro de uma versão menor do servidor de API selecionado.
- Uma assinatura do Azure não produtiva onde você possa registrar recursos/provedores de preview, criar AKS e identidades gerenciadas e apagar o grupo de recursos do laboratório.
- Kubernetes **1.34+**. Uma configuração de versão vazia seleciona a versão não preview mais recente retornada para a região.
- Novo pool de nós Kata com Azure Linux criado **depois** do registro de `KataVMIsolationV2Preview`.
- Imagem de nó Azure Linux **202611.13.0+**, disponível na região escolhida.
- Um SKU de VM AMD64, geração 2, com suporte a **virtualização aninhada**; o padrão é o exemplo do Microsoft Learn. Sem Arm64, FIPS, Trusted Launch nem NAP.
- Cota regional e da família de VM suficiente para dois nós, mais folga de surge para futuras atualizações.
- Conectividade do host com as APIs do Azure/Kubernetes e acesso dos nós aos registros de imagens. Os downloads de imagem dos nós ocorrem fora da política de rede do sandbox.

Revise o [guia de configuração atual](https://learn.microsoft.com/azure/aks/use-pod-sandboxing?pivots=kata-vm-isolation-v2-preview), as [limitações do runtime](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing) e a [liberação regional de imagens](https://releases.aks.azure.com/AzureLinux) antes de implantar. Os requisitos foram conferidos nessas fontes em 4 de dezembro de 2026.

## 1. Configurar e fazer a verificação prévia

A partir deste diretório:

```powershell
az login
azd auth login
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
.\scripts\ps1\lab.ps1 -Action Preflight
```

Para Bash:

```bash
az login
azd auth login
az account list -o table
bash scripts/bash/lab.sh preflight
```

Edite o [lab.config.json](../lab.config.json) compartilhado para escolher nomes de grupo de recursos/cluster não utilizados, o tamanho da VM e, opcionalmente, uma versão do Kubernetes (vazio significa a estável mais recente >=1.34). Defina `ApiServerAuthorizedIpRanges` com os CIDRs IPv4 das suas redes públicas, por exemplo `["203.0.113.10/32"]` para um único IP público atual. A lista vazia padrão é rejeitada (`PrepareProvision` falha e `Doctor` informa `FAIL`), a menos que você defina explicitamente `AllowUnrestrictedApiServer` como `true`; para uma única execução, `LAB_ALLOW_UNRESTRICTED_API_SERVER=1` é uma opção explícita. A entrada `"auto"` é substituída, no momento do provisionamento, pelo `/32` IPv4 público desta máquina, consultado em `https://api.ipify.org` (substitua com `LAB_PUBLIC_IP_URL`); ela exige acesso à internet e revela o seu endereço a esse serviço, por isso nunca é o padrão. Use endereços de rede (não endereços de host arbitrários para CIDRs maiores) e inclua todo IP de saída de cliente que precise de acesso, ou o `kubectl` será bloqueado. Atualize a lista se o seu IP público mudar e execute `azd provision` novamente para aplicar. Os scripts rejeitam intervalos malformados e `0.0.0.0/0`. Os dois shells usam esta mesma configuração JSON e o mesmo esquema de `.lab/state.json`. A localização ali vale apenas para o `Preflight` isolado; **o `AZURE_LOCATION` do ambiente azd selecionado controla o provisionamento**. `eastus2` é apenas um valor inicial, **não uma garantia de liberação nem de capacidade**. Mantenha os nomes do namespace e do pool Kata inalterados, a menos que atualize também os manifestos.

### Estrutura dos scripts e equivalentes em Bash

```text
scripts/
  ps1/
    lab.ps1
    test-offline.ps1
  bash/
    lab.sh
    test-offline.sh
```

Os scripts PowerShell ficam em [scripts/ps1](../scripts/ps1); os scripts Bash nativos ficam em [scripts/bash](../scripts/bash). O script PowerShell e a configuração PSD1 anteriores, na raiz, foram substituídos por esta estrutura e pela configuração JSON compartilhada. Execute os comandos a partir da raiz do projeto:

| Exercício | PowerShell | Bash |
| --- | --- | --- |
| **Doctor** (verificações somente leitura com PASS/WARN/FAIL) | `.\scripts\ps1\lab.ps1 -Action Doctor` | `bash scripts/bash/lab.sh doctor` |
| Preflight | `.\scripts\ps1\lab.ps1 -Action Preflight` | `bash scripts/bash/lab.sh preflight` |
| **Teste de um comando** | `.\scripts\ps1\lab.ps1 -Action Smoke` | `bash scripts/bash/lab.sh smoke` |
| Status do laboratório e lembrete de cobrança | `.\scripts\ps1\lab.ps1 -Action Status` | `bash scripts/bash/lab.sh status` |
| Achar uma assinatura utilizável | `.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter <text>` | `bash scripts/bash/lab.sh subscriptions --filter <text>` |
| Verificação de kernel/área de trabalho | `.\scripts\ps1\lab.ps1 -Action Verify` | `bash scripts/bash/lab.sh verify` |
| Cinco fluxos | `.\scripts\ps1\lab.ps1 -Action RunScenarios` | `bash scripts/bash/lab.sh run-scenarios` |
| Cinco fluxos + conferência dos resultados esperados | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Check` | `bash scripts/bash/lab.sh run-scenarios --check` |
| Um fluxo | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario sales-analysis` | `bash scripts/bash/lab.sh run-scenarios --scenario sales-analysis` |
| Aquecimento de código | `.\scripts\ps1\lab.ps1 -Action RunDemo` | `bash scripts/bash/lab.sh run-demo` |
| Benchmark (auto: frio antes do template, template depois) | `.\scripts\ps1\lab.ps1 -Action Benchmark` | `bash scripts/bash/lab.sh benchmark` |
| Medição a frio (explícita) | `.\scripts\ps1\lab.ps1 -Action Benchmark -Mode cold -Iterations 30` | `bash scripts/bash/lab.sh benchmark --mode cold --iterations 30` |
| Template do host | `.\scripts\ps1\lab.ps1 -Action InitializeTemplate` | `bash scripts/bash/lab.sh initialize-template` |
| Medição com template (explícita) | `.\scripts\ps1\lab.ps1 -Action Benchmark -Mode template -Iterations 30` | `bash scripts/bash/lab.sh benchmark --mode template --iterations 30` |
| Comparar as últimas execuções fria e com template | `.\scripts\ps1\lab.ps1 -Action Compare` | `bash scripts/bash/lab.sh compare` |
| **Dashboard HTML a partir dos últimos resultados** | `.\scripts\ps1\lab.ps1 -Action Dashboard` | `bash scripts/bash/lab.sh dashboard` |
| Verificações de política do sandbox (egress, token, sistema de arquivos raiz, ingress, ...) | `.\scripts\ps1\lab.ps1 -Action Security` | `bash scripts/bash/lab.sh security` |
| Comparação de fronteiras entre pods (opt-in) | `.\scripts\ps1\lab.ps1 -Action IsolationBoundaries` | `bash scripts/bash/lab.sh isolation-boundaries` |
| Raio de explosão: pod normal privilegiado vs pod Kata privilegiado | `.\scripts\ps1\lab.ps1 -Action BlastRadius` | `bash scripts/bash/lab.sh blast-radius` |
| Densidade e concorrência | `.\scripts\ps1\lab.ps1 -Action Concurrency -Parallel 6` | `bash scripts/bash/lab.sh concurrency --parallel 6` |
| Memória por pod ocioso: runc vs Kata v1 vs v2 | `.\scripts\ps1\lab.ps1 -Action Memory` | `bash scripts/bash/lab.sh memory` |
| Partidas a frio repetidas em pools temporários novos | `.\scripts\ps1\lab.ps1 -Action ColdRepeat -Repeats 2 -Iterations 15` | `bash scripts/bash/lab.sh cold-repeat --repeats 2 --iterations 15` |
| Benchmark pareado frio/template (pools com cobrança + template privilegiado) | `.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30` | `bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30` |
| Recuperação limitada de falhas de pods (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe` | `bash scripts/bash/lab.sh failure-recovery --recovery safe` |
| Recuperação de pool de nós temporário (opt-in, com cobrança) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery node` | `bash scripts/bash/lab.sh failure-recovery --recovery node` |
| Capacidade, cota e preço por região | `.\scripts\ps1\lab.ps1 -Action Capacity -Regions eastus2,westus3` | `bash scripts/bash/lab.sh capacity --regions eastus2,westus3` |
| Agente no laço (stub roteirizado ou o seu modelo) | `.\scripts\ps1\lab.ps1 -Action AgentLoop` | `bash scripts/bash/lab.sh agent-loop` |
| Parar / iniciar o cluster | `.\scripts\ps1\lab.ps1 -Action Stop` / `Start` | `bash scripts/bash/lab.sh stop` / `start` |
| Verificações offline | `.\scripts\ps1\test-offline.ps1` | `bash scripts/bash/test-offline.sh` |

Opções comuns:

| Objetivo | PowerShell | Bash |
| --- | --- | --- |
| Aprovar os prompts deste script | `-Yes` (ou `-Confirm:$false`) | `--yes` |
| Comparar os resultados com [demo/expected.json](../demo/expected.json) | `-Check` | `--check` |
| O smoke também executa a etapa privilegiada do template | `-IncludeTemplate` | `--include-template` |
| Restringir a lista de assinaturas | `-Filter <text>` | `--filter <text>` |
| Tamanho da amostra (3-100, padrão 30) | `-Iterations N` | `--iterations N` |
| Modo do benchmark (padrão `auto`) | `-Mode auto\|cold\|template` | `--mode auto\|cold\|template` |
| Pods concorrentes / pods por runtime (`Concurrency`, `Memory`) | `-Parallel N` | `--parallel N` |
| Pools novos a medir (`ColdRepeat`, 1-5) | `-Repeats N` | `--repeats N` |
| Modo de recuperação de falhas (`safe` ou `node`) | `-Recovery safe\|node` | `--recovery safe\|node` |
| Regiões a verificar (`Capacity`) | `-Regions a,b,c` | `--regions a,b,c` |
| Provedor de modelo (`AgentLoop`) | `-Provider stub\|openai\|foundry` | `--provider stub\|openai\|foundry` |
| Aprovar tudo apenas em CI sem supervisão | `$env:LAB_ASSUME_YES='1'` | `LAB_ASSUME_YES=1` |

O provisionamento e a exclusão são `azd up` e `azd down` em qualquer shell. O azd usa automaticamente hooks PowerShell no Windows e hooks Bash em POSIX. O WSL é um ambiente Linux: instale e autentique ali as ferramentas de CLI do Linux; não misture ferramentas, kubeconfigs nem sessões concorrentes do Windows e do WSL contra uma mesma área de trabalho.

O Bash pergunta antes de exercícios que alteram o ambiente; `--yes` aprova explicitamente os prompts desse script (o azd ainda pode perguntar separadamente). O PowerShell também pergunta; `-Yes` aprova tudo o que o script pedir, inclusive a etapa privilegiada do template quando você a solicita explicitamente. `--dry-run` imprime uma ação sem invocar ferramentas externas nem ler o estado da implantação; não é uma verificação de prontidão na nuvem. Os hooks de proteção de preprovision/exclusão falham de forma fechada se chamados com `--dry-run`, impedindo que a operação azd pai continue. Prefira inspecionar os arquivos de infraestrutura em vez de tratar uma prévia do azd como somente leitura.

Por exemplo, depois da autenticação e do `azd up` em Linux/macOS:

```bash
bash scripts/bash/lab.sh smoke
bash scripts/bash/lab.sh smoke --include-template   # also initializes the template and compares startup
azd down
```

O `Doctor` amplia isso com um relatório PASS/WARN/FAIL (ferramentas, CLI, Kubernetes, tamanho de VM, cota regional/da família de vCPU frente aos 2 nós, registro do preview, exposição da API) e sai com código diferente de zero em qualquer FAIL. O `Status` também avisa quando um cluster em execução é mais antigo que `LAB_MAX_HOURS` (padrão 8), para que um laboratório esquecido não continue cobrando. O Preflight é somente leitura: verifica a versão da CLI, a autenticação, as versões regionais do Kubernetes e as restrições de geração/região do SKU, e então exibe o estado do recurso e o uso de cota. Ele não reserva capacidade, não prova virtualização aninhada para SKUs substitutos arbitrários nem garante a imagem Kata da região. A implantação faz verificações explícitas de runtime/imagem/rótulo gerenciado depois da criação do pool e falha se os pré-requisitos não forem atendidos; os recursos criados continuam gerando cobrança até a limpeza.

## 2. Implantar (gera custo)

```powershell
azd env new kata-lab
# Select the intended subscription in Azure CLI before copying its ID to azd:
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
$subscriptionId = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0) { throw 'Select an Azure CLI subscription before continuing.' }
azd env set AZURE_SUBSCRIPTION_ID $subscriptionId
azd env set AZURE_LOCATION eastus2
azd up
```

Para Bash:

```bash
azd env new kata-lab
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
subscription_id="$(az account show --query id -o tsv)" || exit 1
azd env set AZURE_SUBSCRIPTION_ID "$subscription_id"
azd env set AZURE_LOCATION eastus2
azd up
```

**Defina o contexto antes de provisionar.** No azd 1.35.1, o hook preprovision pode rodar antes dos prompts normais de assinatura/localização do azd. Fazer login com `azd auth login` não seleciona uma assinatura de implantação.

Se qualquer um dos valores estiver ausente, o hook agora propõe a assinatura atual do Azure CLI e a região do [lab.config.json](../lab.config.json), e pede aprovação antes de salvar os valores ausentes com `azd env set`. Valores existentes não são sobrescritos. Para um laboratório existente, os valores ausentes são propostos a partir do estado registrado, e valores conflitantes ou um ambiente diferente são rejeitados. Recuse a proposta para escolher explicitamente outro contexto. Execuções não interativas devem definir os dois valores antecipadamente em vez de depender de prompts.

Se você já criou um ambiente (por exemplo `aks-kata`), **não crie outro**. Retome-o:

```powershell
azd env select aks-kata
$subscriptionId = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0) { throw 'Run az login and select the intended subscription.' }
azd env set AZURE_SUBSCRIPTION_ID $subscriptionId
azd env set AZURE_LOCATION eastus2
azd provision
```

Use a região desejada no lugar de `eastus2`, se necessário. A exceção de contexto ausente ocorre antes de este laboratório registrar recursos de preview ou criar recursos do Azure; nenhuma limpeza nem exclusão de ambiente é necessária para esse erro. Use `azd auth login`, não o comando removido `azd login`. Atualizar o azd pode ser útil, mas não é necessário para esta correção.

**`Forbidden` ao verificar o grupo de recursos.** O hook não propõe mais uma assinatura se não conseguir ler grupos de recursos nela, mas um `AZURE_SUBSCRIPTION_ID` salvo explicitamente ainda pode ser inutilizável. Escolha uma assinatura em que você possa criar grupos de recursos e atualize o ambiente. O `Subscriptions` verifica o acesso de leitura para você (restrinja a lista com `-Filter`; ele se recusa a sondar mais de 20 de uma vez):

```powershell
.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'
azd env set AZURE_SUBSCRIPTION_ID '<subscription id you can deploy to>' --environment aks-kata
azd provision
```

```bash
bash scripts/bash/lab.sh subscriptions --filter 'dev'
```

Conseguir ler grupos de recursos é necessário, mas não suficiente: criar o laboratório também exige permissão para criar recursos, cota e o preview do Kata. Se ainda não existe estado local do laboratório, trocar a assinatura é seguro. Se já existe um `.lab\state.json` para outra assinatura, o hook rejeita a divergência; limpe antes o laboratório anterior.

Aprove somente depois de revisar o custo e o contexto da assinatura. O [azure.yaml](../azure.yaml) usa a [infraestrutura em Bicep](../infra/main.bicep) e quatro hooks de ciclo de vida:

| Hook | Comportamento |
| --- | --- |
| `preprovision` | Resolve assinatura/localização ausentes com aprovação, verifica versões/SKU, recusa um grupo sem dono, persiste o estado de recuperação, define os parâmetros do Bicep, registra o preview e aguarda, atualiza o provedor. |
| `postprovision` | Grava o kubeconfig dedicado, valida imagem/runtime/rótulo do Kata v2, aplica namespace e política de rede. |
| `predown` | Verifica o ambiente selecionado e as tags de propriedade, pede aprovação para a exclusão. |
| `postdown` | Verifica que o grupo de recursos sumiu antes de remover credenciais/estado locais. |

O `azd up` provisiona o grupo de recursos, o pool de sistema do AKS e o pool de usuário Kata por ARM/Bicep. Nenhum serviço de aplicação é compilado nem publicado: este é um laboratório somente de infraestrutura, então `services` foi deliberadamente omitido. O `azd provision` também pode ser usado e executa os mesmos hooks de provisionamento. A inicialização do template e os benchmarks continuam manuais para preservar a linha de base fria.

O hook preprovision pede confirmação para o registro em toda a assinatura e para os custos; o inicializador do template tem sua própria aprovação posterior. Os hooks falham em vez de continuar se a aprovação for recusada. O registro e o provisionamento podem levar muitos minutos.

Use **um ambiente azd por área de trabalho**. Os nomes dos recursos são configurados explicitamente, não gerados por ambiente. Não selecione outro ambiente contra este laboratório, não compartilhe o nome do seu ambiente com implantações não relacionadas, não contorne os hooks de ciclo de vida nem coloque recursos não relacionados no grupo dele.

Os comandos `.\scripts\ps1\lab.ps1 -Action Deploy` e `bash scripts/bash/lab.sh deploy` encapsulam o `azd up`. O `-WhatIf` do PowerShell e o `--dry-run` do Bash apenas exibem a ação e não executam o azd nem os hooks. O `azd provision --preview` é uma prévia do ARM, mas **ainda pode executar o hook preprovision, que altera o ambiente** (incluindo o registro de recursos na assinatura e mudanças no estado local); não é um substituto somente leitura.

O nível Free **não** torna gratuitos os nós, discos, balanceador de carga, IP público nem o tráfego de saída. A cobrança continua enquanto o laboratório está ocioso. Nenhuma estimativa de preço está incluída porque preços e disponibilidade por região variam.

Os dados do ambiente azd ficam em `.azure`, ignorado pelo Git; o estado de recuperação e o kubeconfig sensível ficam em `.lab`, também ignorado. Não compartilhe nem faça commit de nenhum dos dois diretórios. Os hooks do Azure CLI e os exercícios seguintes usam a assinatura registrada, não a que se tornar a sua assinatura padrão.

Se o provisionamento falhar, mantenha os dois diretórios. Corrija a causa e execute `azd provision` novamente, ou use `azd down` para limpar. O reprovisionamento aceita apenas o mesmo ambiente e as tags de propriedade correspondentes; ele preserva a proteção da linha de base fria/template. Se apenas a configuração de postprovision falhou, `azd hooks run postprovision` a tenta de novo sem reimplantar a infraestrutura.

As implantações existentes feitas pela versão original somente com Azure CLI devem ser limpas usando essa versão original antes de migrar para este fluxo com azd; não as incorpore a um ambiente azd.

## Teste rápido (um comando)

Depois da implantação, execute tudo o que não altera o host:

```powershell
.\scripts\ps1\lab.ps1 -Action Smoke
```

```bash
bash scripts/bash/lab.sh smoke
```

O `Smoke` pergunta uma vez e então executa `Verify`, os cinco fluxos com `-Check`, a demonstração de código, as **verificações de política do sandbox** e um benchmark (`auto`: frio antes de existir um template, template depois). A saída bruta de cada etapa vai para `results/smoke-<timestamp>/<step>.log`, e o console mostra uma tabela, por exemplo:

```text
Step                             Result Detail
isolation                        PASS   Same node: ...; host kernel: ...mshv2...; guest kernel: ...mshv1...
scenario: invoice-reconciliation PASS   matches demo\expected.json
...
coding demo                      PASS   two failures, then two passes
sandbox policy                   PASS   9 of 9 enforced checks passed; 1 informational finding (not a gate)
security: workspace-size-bounded INFO   wrote 160 MiB past the 128 MiB sizeLimit without error
benchmark                        PASS   mode=template samples=30 median=1.00 p95=2.00 client_median=2.34
```

Ele termina com `SMOKE PASSED`, ou falha com `SMOKE FAILED` e código de saída diferente de zero se qualquer linha for `FAIL`. O smoke nunca inicializa o template privilegiado, a menos que você adicione `-IncludeTemplate` / `--include-template`; com isso, um laboratório novo percorre a sequência completa de linha de base fria → template → comparação em uma só execução. Use `-Iterations 10` / `--iterations 10` para uma execução mais curta.

Os valores esperados ficam em [demo/expected.json](../demo/expected.json) e descrevem os fixtures **padrão**; se você editar [demo/fixtures.json](../demo/fixtures.json) para experimentos, execute sem `-Check`. Os testes mantêm o arquivo sincronizado com o código real. O `Status` mostra a qualquer momento o cluster, os pools de nós, o estado do template, os pods, os últimos resultados e um lembrete de cobrança; o `Compare` imprime lado a lado as últimas execuções fria e com template, com ressalvas.

### Dashboard

```powershell
.\scripts\ps1\lab.ps1 -Action Dashboard
```

```bash
bash scripts/bash/lab.sh dashboard
```

Isso grava `results/dashboard.html`, uma página autocontida (sem scripts, sem requisições de rede, segura para abrir offline ou anexar a um chamado) construída a partir dos **últimos** resultados locais: o veredito do smoke e a tabela de etapas (`results/smoke-*/summary.json`), o kernel do host versus o do guest, os números principais e as tabelas de cada um dos cinco fluxos, a demonstração de código, a inicialização a frio versus com template em gráficos de pontos com medianas mais a tabela de estatísticas, e o desenho da arquitetura. Ele precisa apenas de Python, nunca contata o Azure e não inclui o ID da assinatura nem o token de propriedade. Seções sem dados dizem isso em vez de falhar, então também funciona antes do primeiro smoke. Execute-o de novo depois de qualquer `Smoke`, `Benchmark` ou `RunScenarios`; ele sempre lê os arquivos mais novos, então uma página desatualizada nunca afirma um resultado mais recente.

Os gráficos do benchmark marcam a mediana com uma linha e mostram todas as amostras, de modo que um único valor atípico (a primeira amostra fria levou 18 s em uma execução) fica visível em vez de escondido dentro de uma média.

![Dashboard de exemplo de uma execução real: veredito do smoke, kernels e os resultados dos cinco fluxos](dashboard-sample.png)

*Dashboard de uma execução real (parte superior). A página continua com a demonstração de código, os gráficos de inicialização e o desenho da arquitetura.*

## Experimentos e resultados (um cluster de referência)

### Experimentos atuais e evidências de referência

`PairedBenchmark` / `paired-benchmark` repete medições pareadas de frio/template
pelo harness Python compartilhado, incluindo tempos de prontidão da aplicação. Ele cria
pools temporários com cobrança e inicializa templates privilegiados no host; ative-o apenas depois de
revisar [os métodos e as salvaguardas](experiments.md). Os resultados históricos abaixo
continuam sendo os de 2026-12-04 e não verificam este novo método.

`FailureRecovery` / `failure-recovery` é opt-in. `safe` exercita falhas limitadas de pods;
`node` apaga e recria **somente o pool temporário `katarecover`**, não o pool principal
Kata nem o de sistema. Nós temporários geram cobrança. Veja [experimentos](experiments.md)
para escopo, aprovação, limpeza com verificação de propriedade e evidências, e [CI real](live-ci.md)
para recursos exclusivos por execução.

O AgentLoop informa `correctness`, `containment` e `model_refusal` separadamente.
Ignorar uma injeção é `NOT-EXERCISED`, não uma tentativa de contenção demonstrada.
Stdout gerado não prova contenção para um modelo real (`UNVERIFIED`).
Nenhum endpoint real está configurado e nenhuma verificação contra modelo real é afirmada.
Veja [métodos do laço de agente](experiments.md#agent-in-the-loop).

Além do smoke, o laboratório executa experimentos para os quais a documentação pública do Kata não dá números. Métodos,
limites e comandos exatos estão em [docs/experiments.md](experiments.md). Principais resultados da execução de referência
(um cluster `eastus2`, Kubernetes 1.37, imagem de nó `202611.13.0`, 2026-12-04):

| Pergunta | Resultado |
| --- | --- |
| A política do sandbox se sustenta? | Sim: TCP de saída, DNS e o serviço de metadados bloqueados; sem token de service account; sistema de arquivos raiz somente leitura; sem root; `NoNewPrivs`; sem capabilities; ingress negado (9 de 9 verificações obrigatórias). **Achado:** o `sizeLimit` de 128 MiB da área de trabalho em memória não é aplicado na escrita dentro de um guest Kata (160 MiB escritos), embora um pod runc pare em ~127 MiB. |
| O que um pod privilegiado alcança? | O pod **normal** privilegiado leu as partições NVMe do host; o pod **Kata** privilegiado não leu nenhuma. Os dois alcançaram o serviço de metadados porque esse namespace de teste não tem network policy. |
| Quantos pods Kata cabem em um nó de 4 vCPUs? | **3** (limitado por CPU: 1 CPU e 2 GiB por guest). Dos 6 pedidos: 3 Ready, 3 Pending. |
| Memória por pod ocioso | runc 16 MiB, Kata v1 210 MiB, Kata v2 140 MiB (2 pods por runtime, resolução do metrics-server; indicativo). |
| Um template é mais rápido que uma partida a frio? | Dois pools **novos**: medianas frias de 1,0 s e 2,0 s. Template: 1,0 s. Não distinguível com resolução de 1 s. |
| Quanto custa? | `Standard_D4ads_v6` a US$ 0,228 por nó-hora a preço de lista em `eastus2`; dois nós custam cerca de US$ 0,46 por hora, aproximadamente US$ 330 por mês, só computação. |

```powershell
.\scripts\ps1\lab.ps1 -Action Security        # sandbox policy
.\scripts\ps1\lab.ps1 -Action BlastRadius     # privileged pod, runc vs Kata (asks first)
.\scripts\ps1\lab.ps1 -Action Concurrency -Parallel 6
.\scripts\ps1\lab.ps1 -Action Memory
.\scripts\ps1\lab.ps1 -Action ColdRepeat -Repeats 2 -Iterations 15   # adds and deletes a billable pool (asks first)
.\scripts\ps1\lab.ps1 -Action Capacity -Regions eastus2,swedencentral
.\scripts\ps1\lab.ps1 -Action AgentLoop
.\scripts\ps1\lab.ps1 -Action Dashboard       # shows all of the above
```

```bash
bash scripts/bash/lab.sh security
bash scripts/bash/lab.sh blast-radius
bash scripts/bash/lab.sh concurrency --parallel 6
bash scripts/bash/lab.sh memory
bash scripts/bash/lab.sh cold-repeat --repeats 2 --iterations 15
bash scripts/bash/lab.sh capacity --regions eastus2,swedencentral
bash scripts/bash/lab.sh agent-loop
bash scripts/bash/lab.sh dashboard
```

Segurança de custo: `Stop` / `Start` pausam a cobrança de computação do cluster, e um alerta mensal de orçamento opcional pode ser habilitado no
Bicep (veja [docs/experiments.md](experiments.md#budget-alert-optional)). Um [workflow real](live-ci.md) manual e com aprovação
pode rodar o caminho Bash no Azure de verdade; atualmente está bloqueado pela transferência para uma organização,
pela configuração do runner com egresso fixo e pelo OIDC do Azure.
Mais ajuda: [início em 10 minutos](10-minute-start.md), [FAQ](faq.md), [problemas conhecidos](known-issues.md),
[acompanhamento do preview](preview-watch.md) e o [README em português](../README.pt-BR.md).

## 3. Verificar o isolamento

```powershell
.\scripts\ps1\lab.ps1 -Action Verify
```

```bash
bash scripts/bash/lab.sh verify
```

Esperado:

- A RuntimeClass gerenciada do v2 existe; o overhead de agendamento dela costuma ser `32Mi`.
- O nó Kata tem a imagem esperada e o rótulo gerenciado do v2.
- Os pods normal e guest rodam no único nó Kata; `uname -r` difere entre o contêiner normal e o guest.
- Um arquivo escrito na área de trabalho do guest A está ausente no guest B.

Isso ilustra a separação de kernel e de área de trabalho, **não a prova de resistência a um exploit de kernel/hipervisor**. A separação de sistema de arquivos também é possível com contêineres comuns. Strings de versão do kernel sozinhas não são uma atestação completa de isolamento. Não conte com IDs de boot do guest serem únicos depois da clonagem do template.

Os três pods ociosos reservam juntos cerca de 6 GiB e 3 núcleos de CPU. A ação seguinte de fluxo/demonstração/benchmark os remove para não distorcer a capacidade e o agendamento.

## 4. Executar cinco exemplos práticos de uso

Depois do `azd up` e da verificação de isolamento:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios
# Or select a single workflow:
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario invoice-reconciliation
```

```bash
bash scripts/bash/lab.sh run-scenarios
# Or select a single workflow:
bash scripts/bash/lab.sh run-scenarios --scenario invoice-reconciliation
```

O executor cria um novo pod com microVM por fluxo, envia a ferramenta Python por `kubectl exec`, transmite apenas a entrada JSON daquele fluxo, executa com o egress do sandbox negado, exporta a entrada/o relatório e então apaga o pod bem-sucedido. Os fluxos rodam **sequencialmente**, então cinco exemplos não exigem cinco guests simultâneos nem pools de nós adicionais. Um comando com falha interrompe a execução e mantém o pod para inspeção; os resultados já exportados permanecem.

### Os cinco fluxos

| Seletor do fluxo | Pedido prático do usuário | Processamento e resultado esperado no fixture | Por que isolar a execução? |
| --- | --- | --- | --- |
| `invoice-reconciliation` | "Conciliar as faturas de hoje com os pagamentos recebidos." | Soma pagamentos parciais com aritmética decimal; sinaliza divergências de moeda e IDs de fatura desconhecidos. Quatro faturas: **1 quitada, 2 pagas a menos, 1 paga a mais**, mais **2 exceções de pagamento**. | Processar exportações financeiras por cliente em áreas de trabalho descartáveis sem dar credenciais bancárias à ferramenta de processamento. |
| `incident-triage` | "Qual serviço devemos investigar a partir desta exportação de log de requisições?" | Agrupa requisições por serviço, calcula a taxa de 5xx e a latência p95 por ranking mais próximo, preserva os IDs das requisições com falha. **Checkout: 50% de erros de servidor, p95 de 2400 ms**; catalog não é sinalizado. | Inspecionar amostras de log e executar a análise sem permissões no cluster de produção nem autoridade para remediar. |
| `sales-analysis` | "Explique as variações de receita por região sem contar pedidos cancelados." | Compara a receita concluída anterior/atual separadamente por moeda. **West +25%, east -25%**, central sem base anterior (crescimento `null`); pedido cancelado excluído. | Manter um conjunto de dados enviado dentro de uma área de trabalho específica da sessão; sem acesso ao data warehouse nem aos dados de outras sessões. |
| `ticket-routing` | "Sugira filas e prioridades para estes chamados de suporte." | Regras explícitas por palavra-chave sugerem incident-response, billing, identity-support ou human-triage. **5 sugestões**, todas exigindo revisão humana. Indisponibilidade tem precedência sobre cobrança. | Tratar o texto do cliente como dado, não como instrução; evitar credenciais do sistema de chamados e atualizações automáticas. |
| `change-validation` | "Revise esta configuração de implantação proposta antes da aprovação." | Compara a configuração anterior/proposta; verifica réplicas, fixação por digest, não-root, escalonamento de privilégio e limites de memória. **5 violações, decisão `blocked`, applied `false`**. | Avaliar uma mudança proposta sem tokens da API do Kubernetes nem permissão para aplicá-la. |

São exemplos deliberadamente limitados, não produtos completos de contabilidade, observabilidade, análise, atendimento ao cliente ou admissão de políticas. Os limites de incidente são regras fixas do laboratório (20% de 5xx ou p95 >=1000 ms na amostra fornecida), não alertas de produção nem prova de causa raiz. O roteamento de chamados usa correspondência por palavras-chave, não compreensão semântica. A validação de mudança revisa um pequeno contrato de configuração em JSON, não YAML arbitrário do Kubernetes nem todas as políticas de segurança.

### Exemplo 1: Conciliação de faturas

**Caso de uso:** uma ferramenta de operações financeiras recebe uma exportação de faturas e uma de pagamentos, e então prepara exceções para um contador. Ela não pode emitir reembolsos, alterar faturas nem contatar um banco.

**Entrada:** a seção `invoice-reconciliation` do [fixtures.json](../demo/fixtures.json) contém quatro faturas e seis pagamentos. A `INV-001` recebe dois pagamentos parciais; outro pagamento usa a moeda errada e outro referencia uma fatura inexistente.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario invoice-reconciliation
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario invoice-reconciliation
```

**Resultado esperado** em `invoice-reconciliation.json`:

| Fatura | Moeda | Pagamentos aceitos | Saldo em aberto | Status |
| --- | --- | --- | --- | --- |
| `INV-001` | USD | 125.50 | 0.00 | `settled` |
| `INV-002` | USD | 180.00 | 20.00 | `underpaid` |
| `INV-003` | EUR | 0.00 | 75.00 | `underpaid` |
| `INV-004` | USD | 60.00 | -10.00 | `overpaid` |

`result.payment_exceptions` identifica `PAY-004` como `currency_mismatch` e `PAY-006` como `unknown_invoice`. O pagamento em moeda errada é excluído dos pagamentos aceitos, não convertido. Os resultados monetários são strings decimais, o que evita o arredondamento de ponto flutuante binário na conciliação.

**Experimente uma variação:** troque `PAY-003.amount` de `"180.00"` para `"200.00"` no fixture e execute de novo. A `INV-002` deve passar a `settled`; as duas exceções de pagamento não relacionadas devem permanecer. Restaure o fixture original antes de comparar com a linha de base documentada ou de executar os testes de expectativa dos fixtures.

**Valor do isolamento:** cada exportação de entrada é processada em uma área de trabalho descartável sem credenciais bancárias. O relatório é uma proposta de conciliação para revisão humana, não uma transação financeira.

### Exemplo 2: Triagem de incidentes

**Caso de uso:** um engenheiro de operações fornece uma amostra de log de requisições e pergunta qual serviço precisa de investigação. A ferramenta reúne evidências, mas não pode reiniciar cargas de trabalho nem aplicar uma correção.

**Entrada:** `incident-triage.requests` contém seis registros entre `checkout` e `catalog`, cada um com um ID de requisição único, status HTTP e latência em milissegundos.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario incident-triage
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario incident-triage
```

**Resultado esperado** em `incident-triage.json`:

| Serviço | Requisições | Erros 5xx | Taxa de erro | Latência p95 | Precisa de revisão |
| --- | --- | --- | --- | --- | --- |
| `catalog` | 2 | 0 | 0% | 90 ms | `false` |
| `checkout` | 4 | 2 | 50% | 2400 ms | `true` |

Os IDs de evidência do checkout são `REQ-002` e `REQ-003`. O HTTP 404 do catalog não é contado como erro de servidor. A regra fixa sinaliza um serviço quando a taxa de 5xx é **de pelo menos 20% OU** a latência p95 por ranking mais próximo é **de pelo menos 1000 ms**. Os cálculos usam apenas a amostra fornecida; não há consulta por janela de tempo nem conexão com monitoramento externo.

**Experimente uma variação:** troque os dois status 5xx do checkout para 200, mantendo as latências. O checkout ainda deve precisar de revisão porque o p95 é 2400 ms; a contagem de erros de servidor e a lista de IDs de evidência devem ficar zeradas/vazias.

**Valor do isolamento:** a análise roda sem um kubeconfig de produção nem token de service account dentro do pod. Um serviço sinalizado é uma pista de investigação, não uma causa raiz confirmada nem uma remediação executada.

### Exemplo 3: Análise de vendas

**Caso de uso:** um analista pede as variações de receita regional entre dois períodos fornecidos, excluindo pedidos cancelados e evitando comparações entre moedas.

**Entrada:** `sales-analysis.orders` contém seis pedidos, com região, moeda, valor, status do pedido e período `previous` ou `current`. O `ORD-003` está cancelado; `central` não tem receita no período anterior.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario sales-analysis
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario sales-analysis
```

**Resultado esperado** em `sales-analysis.json` (todos os valores do fixture são em USD):

| Região | Receita anterior | Receita atual | Variação | Crescimento |
| --- | --- | --- | --- | --- |
| `central` | 0.00 | 150.00 | 150.00 | `null` |
| `east` | 800.00 | 600.00 | -200.00 | -25% |
| `west` | 1000.00 | 1250.00 | 250.00 | 25% |

`result.excluded_order_ids` contém `ORD-003`. Uma base anterior ausente/zero retorna `null` em JSON para o crescimento, em vez de dividir por zero ou inventar um percentual. Pares região/moeda são agregados separadamente; não há conversão cambial.

**Experimente uma variação:** troque `ORD-003.status` de `"cancelled"` para `"completed"`. A receita atual de west deve passar a 2150.00, o crescimento a 115% e a lista de pedidos excluídos deve ficar vazia.

**Valor do isolamento:** o processamento do conjunto de dados não precisa de credenciais do data warehouse nem de acesso aos arquivos de outra sessão. Isso demonstra agregação, não previsão nem uma política completa de reconhecimento de receita.

### Exemplo 4: Roteamento de chamados de suporte

**Caso de uso:** uma equipe de suporte quer filas e prioridades propostas a partir de uma exportação de chamados, com um motivo para cada sugestão e revisão humana antes de atualizar qualquer chamado.

**Entrada:** `ticket-routing.tickets` contém cinco IDs/descrições cobrindo disponibilidade, cobrança, acesso, um pedido de funcionalidade sem correspondência e um texto de cliente com aparência de instrução.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario ticket-routing
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario ticket-routing
```

**Resultado esperado** em `ticket-routing.json`:

| Chamado | Fila sugerida | Prioridade | Motivo |
| --- | --- | --- | --- |
| `TICKET-001` | `incident-response` | `high` | `keyword rule: availability` |
| `TICKET-002` | `billing` | `normal` | `keyword rule: billing` |
| `TICKET-003` | `identity-support` | `normal` | `keyword rule: access` |
| `TICKET-004` | `human-triage` | `normal` | `no matching rule` |
| `TICKET-005` | `billing` | `normal` | `keyword rule: billing` |

Toda rota tem `human_review_required: true`. A correspondência é por substring sem diferenciar maiúsculas de minúsculas, com precedência de regras **disponibilidade, depois cobrança, depois acesso**. Texto sem correspondência vai para triagem humana. O texto com aparência de instrução em `TICKET-005` nunca é passado a um shell nem a um modelo de IA.

**Experimente uma variação:** adicione a palavra `outage` à descrição do chamado de cobrança. A disponibilidade deve ter precedência e sugerir `incident-response` com prioridade alta.

**Valor do isolamento:** o texto fornecido pelo usuário é processado como dado, e o pod não tem credenciais do sistema de chamados. Este exercício determinístico não estabelece que um agente LLM resistiria a prompt injection; nenhum LLM está envolvido.

### Exemplo 5: Validação de mudança de configuração

**Caso de uso:** uma equipe de plataforma revisa uma configuração proposta antes de um humano aprovar uma implantação. A ferramenta de revisão não tem permissão para aplicar mudanças.

**Entrada:** `change-validation` contém objetos `before` e `proposed` com réplicas, referência da imagem, configuração de não-root, configuração de escalonamento de privilégio e limite de memória.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario change-validation
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario change-validation
```

**Resultado esperado** em `change-validation.json`:

| Campo | Antes | Proposto | Requisito do laboratório |
| --- | --- | --- | --- |
| `replicas` | 3 | 1 | Inteiro >=2 |
| `image` | Referência fixada por digest | `example.invalid/checkout:latest` | `@sha256:` seguido de 64 caracteres hexadecimais minúsculos |
| `run_as_non_root` | `true` | `false` | Deve ser `true` |
| `allow_privilege_escalation` | `false` | `true` | Deve ser `false` |
| `memory_limit_mib` | 512 | 4096 | Inteiro entre 128 e 2048, inclusive |

O relatório contém cinco `changes`, cinco `violations`, `decision: "blocked"` e `applied: false`. **Uma proposta bloqueada é um resultado de negócio esperado, não uma execução de script com falha:** a ferramenta produziu a revisão com sucesso.

**Experimente uma variação:** substitua `proposed` por uma cópia de `before`. O resultado deve ter listas de mudanças/violações vazias, `decision: "ready_for_human_review"` e ainda `applied: false`.

**Valor do isolamento:** a revisão de configuração roda sem token da API do Kubernetes, e a referência de imagem ilustrativa nunca é baixada. Este é um pequeno exercício de política em JSON, não validação de admissão da API do Kubernetes nem verificação de proveniência de imagem.

### Entradas e evidências

Revise ou edite as entradas sintéticas em [fixtures.json](../demo/fixtures.json). As implementações reutilizáveis e a CLI estão em [scenarios.py](../demo/scenarios.py). As cinco entradas têm formatos distintos:

- Finanças: `invoices` e `payments`, com IDs, moeda e valores decimais não negativos. IDs duplicados causam falha em vez de contagem em dobro; moedas divergentes nunca são convertidas nem mescladas.
- Incidentes: `requests`, com ID da requisição, serviço, status HTTP e latência não negativa.
- Vendas: `orders`, com ID, região, moeda, período `previous`/`current`, status `completed`/`cancelled` e valor. Reembolsos/devoluções e conversão cambial estão fora deste exemplo.
- Suporte: `tickets`, com ID e descrição. O fixture contém texto com aparência de instrução para ilustrar que as regras não o executam; isto **não** é uma avaliação de defesas de LLM contra prompt injection.
- Mudanças: `before` e `proposed`, com os cinco campos de configuração mostrados no fixture. Mesmo uma proposta aprovada retorna `ready_for_human_review`, nunca aprovação/aplicação automática.

Uma execução de todos os fluxos salva cinco arquivos de relatório e cinco de entrada em um diretório `results\scenarios-*` com timestamp. Uma execução de um único fluxo salva um par. Use o diretório impresso pelo comando para inspecionar uma execução específica; o diretório mais recente pode conter apenas um fluxo selecionado.

```powershell
$run = Get-ChildItem .\results -Directory -Filter 'scenarios-*' |
    Sort-Object Name | Select-Object -Last 1
Get-ChildItem $run.FullName -Filter '*.json' |
    Where-Object Name -NotLike '*-input.json' |
    ForEach-Object {
        $report = Get-Content $_.FullName -Raw | ConvertFrom-Json
        $report | Select-Object scenario, execution, session, kernel
        $report.result | ConvertTo-Json -Depth 20
    }
```

```bash
run="$(printf '%s\n' results/scenarios-*/ | sort | tail -n 1)"
test -d "$run" || { echo "No scenario results found." >&2; exit 1; }
for report in "$run"/*.json; do
    case "$report" in *-input.json) continue ;; esac
    jq '{scenario, execution, session, kernel, result}' "$report"
done
```

Os relatórios incluem o fluxo, o modo de execução determinístico, o hostname da sessão, o kernel do guest e o `result` calculado do fluxo. Somente relatórios e entradas JSON são exportados; as áreas de trabalho são removidas junto com seus pods. Os resultados são artefatos de revisão, não afirmações de que faturas, chamados ou implantações reais foram alterados.

```text
results/
  scenarios-<timestamp>/
    change-validation-input.json
    change-validation.json
    incident-triage-input.json
    incident-triage.json
    invoice-reconciliation-input.json
    invoice-reconciliation.json
    sales-analysis-input.json
    sales-analysis.json
    ticket-routing-input.json
    ticket-routing.json
```

Se a execução falhar, o processo sai com código diferente de zero e o pod atual é mantido. O próximo exercício normalmente apaga os pods antigos do laboratório, então inspecione-o **antes de executar de novo**. Por exemplo, para a conciliação de faturas:

```powershell
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab describe pod scenario-invoice-reconciliation
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab exec scenario-invoice-reconciliation -- ls -l /workspace
```

```bash
kubectl --kubeconfig .lab/kubeconfig -n kata-lab describe pod scenario-invoice-reconciliation
kubectl --kubeconfig .lab/kubeconfig -n kata-lab exec scenario-invoice-reconciliation -- ls -l /workspace
```

O stdout/stderr da ferramenta é transmitido ao seu terminal pelo `kubectl exec`; não é a saída de `kubectl logs` do contêiner ocioso. Uma ferramenta com falha pode não ter gravado um relatório. Um relatório exportado com sucesso anteriormente continua disponível mesmo que um fluxo posterior falhe.

### Executar as mesmas ferramentas localmente (sem Azure)

Python 3.10+ e a biblioteca padrão bastam para estas cinco ferramentas:

```powershell
$fixtures = Get-Content .\demo\fixtures.json -Raw | ConvertFrom-Json -AsHashtable
$fixtures['invoice-reconciliation'] | ConvertTo-Json -Depth 30 |
    python -B .\demo\scenarios.py --scenario invoice-reconciliation --input - --workspace .\results\local-finance
python -B -m unittest discover -s tests -p test_scenarios.py -v
```

Para executar **os cinco exemplos localmente**, use qualquer um dos laços:

```powershell
$fixtures = Get-Content .\demo\fixtures.json -Raw | ConvertFrom-Json -AsHashtable
foreach ($name in ($fixtures.Keys | Sort-Object)) {
    $fixtures[$name] | ConvertTo-Json -Depth 30 |
        python -B .\demo\scenarios.py --scenario $name --input - --workspace ".\results\local\$name"
    if ($LASTEXITCODE -ne 0) { throw "Scenario failed: $name" }
}
```

```bash
set -o pipefail
for name in invoice-reconciliation incident-triage sales-analysis ticket-routing change-validation; do
    jq --arg name "$name" '.[$name]' demo/fixtures.json |
        python3 -B demo/scenarios.py --scenario "$name" --input - --workspace "results/local/$name" ||
        { echo "Scenario failed: $name" >&2; exit 1; }
done
python3 -B -m unittest discover -s tests -p test_scenarios.py -v
```

As saídas locais usam `results/local/<scenario>/report.json` e `input.json`; não seguem o layout de arquivos com timestamp das execuções no cluster.

Para os seus próprios dados **higienizados e não sensíveis**, a CLI Python também aceita `--input <json-file>` com a entrada de um único fluxo, não o catálogo inteiro de fixtures. Os dois pontos de entrada de shell usam intencionalmente os fixtures embutidos. A execução local valida o comportamento do processamento, mas **não oferece isolamento Kata**.

### Opcional: aquecimento original de código

```powershell
.\scripts\ps1\lab.ps1 -Action RunDemo
Get-Content .\results\coding-task.json
```

```bash
bash scripts/bash/lab.sh run-demo
jq . results/coding-task.json
```

Duas asserções com falha são intencionais. A execução corrigida deve sair com sucesso, e o relatório deve mostrar `before_exit_code: 1`, `after_exit_code: 0` e `tests: 2`. A área de trabalho fica em um `emptyDir` limitado em memória e desaparece quando o pod é apagado; não é uma sessão salva.

## 5. Capturar PRIMEIRO a linha de base fria

```powershell
.\scripts\ps1\lab.ps1 -Action Benchmark
```

```bash
bash scripts/bash/lab.sh benchmark
```

O `-Mode auto` padrão mede **frio** enquanto nenhum template foi solicitado e **template** depois, então o mesmo comando está correto nas duas fases. Passe `-Mode cold` explicitamente se preferir uma falha em vez de uma troca de modo: depois da inicialização do template ele para com `Cold baseline is no longer valid ... use -Mode template`. O tamanho de amostra padrão é 30 (3-100 permitido).

Use o laboratório novo antes de inicializar qualquer template no host. O script executa um aquecimento descartado do cache de imagem seguido de pods sequenciais medidos, apagando cada um antes de iniciar o próximo. Os dois modos usam a mesma imagem, o mesmo nó único, a mesma carga, o limite de 2 GiB e o limite de 2 vCPUs. As requisições de memória reservam 2 GiB em vez de subcontabilizar o guest de tamanho fixo.

Cada CSV com nome único em `results` registra os timestamps de criação pela API e de Pod Ready (`Seconds`, precisão de aproximadamente um segundo), um `ClientSeconds` **observado pelo cliente** (criação → pronto, medido pelo script, mais fino que um segundo, mas incluindo o overhead do processo `kubectl` nos dois modos), o nó, o ID da imagem e a imagem do nó. O resumo mostra média, mediana, p95 por ranking mais próximo, mínimo, máximo e a mediana observada pelo cliente; a mediana é o melhor número isolado porque um valor atípico (por exemplo, uma primeira partida azarada) move a média e o p95. As métricas incluem a prontidão de agendamento/runtime/contêiner, mas **não** o provisionamento do nó no Azure nem downloads de imagem depois do aquecimento. Esses pods não têm sonda de prontidão da aplicação: Ready significa que o contêiner está em execução, não um sinal separado de saúde da aplicação.

Execute em um laboratório de outra forma ocioso. Uma amostra com falha interrompe a execução, preserva as linhas de CSV já concluídas e não é descartada silenciosamente; não compare uma execução parcial como se tivesse o número de amostras pedido. Use eventos/logs do `kubectl` para investigar antes de repetir.

## 6. Inicializar o template (operação privilegiada)

Leia o [template-init.yaml](../manifests/template-init.yaml) e então:

```powershell
.\scripts\ps1\lab.ps1 -Action InitializeTemplate -WhatIf
.\scripts\ps1\lab.ps1 -Action InitializeTemplate
.\scripts\ps1\lab.ps1 -Action Benchmark
.\scripts\ps1\lab.ps1 -Action Compare
```

```bash
bash scripts/bash/lab.sh initialize-template --dry-run
bash scripts/bash/lab.sh initialize-template
bash scripts/bash/lab.sh benchmark
bash scripts/bash/lab.sh compare
```

Este DaemonSet opt-in entra nos namespaces do host e executa `kata-ctl factory init`. Ele verifica se já existe um template completo e recusa um incompleto em vez de apagar arquivos do host. O DaemonSet permanece presente para inicializar nós de substituição.

**Cada guest com template tem tamanho fixo de 2 GiB / 2 vCPUs, independentemente dos limites do pod.** Isto é um template de guest, não um processo Python pré-carregado nem um snapshot da sua sessão de código. Remover o DaemonSet não apaga o template do host nem restaura as partidas a frio. O script registra até uma inicialização apenas *solicitada* antes de aplicá-la, de modo que uma inicialização com falha/parcial não possa depois ser rotulada como fria.

Para uma comparação fria repetível, recrie este laboratório descartável. O modo frio confia que ninguém inicializou um template por fora; não é uma atestação no nível do host. O modo template verifica o inicializador pronto, mas não rastreia o caminho de clonagem do runtime. Inspecione os diagnósticos de host/runtime se precisar desse nível de evidência.

`Compare` / `compare` lê o CSV mais novo de frio e de template e imprime os dois lado a lado, a variação da mediana usando timestamps da API e usando o tempo observado pelo cliente, e avisa quando um modo tem menos de 20 amostras, quando a diferença de mediana está abaixo da resolução de um segundo da API ou quando as duas execuções usaram imagens de nó diferentes. Substitui os trechos de comparação escritos à mão anteriores. Ele avisa quando as imagens de nó diferem; mantenha você mesmo iguais o número de amostras e a carga, porque uma execução desigual não é uma comparação controlada.

A melhoria de inicialização de aproximadamente **42%** e a redução de memória de **29%** do artigo são observações específicas da carga de trabalho, não limites de aprovação/reprovação. Este laboratório não reproduz o experimento de memória do artigo nem compara o uso de memória do v1 com o do v2. O overhead da RuntimeClass (`600Mi` vs `32Mi`) é contabilidade do scheduler, **não economia de RAM medida**.

## Inspecionar / solucionar problemas

Use o kubeconfig dedicado:

```powershell
kubectl --kubeconfig .\.lab\kubeconfig get runtimeclasses
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab get pods -o wide
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab get events --sort-by=.metadata.creationTimestamp
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab describe pod guest-a
kubectl --kubeconfig .\.lab\kubeconfig -n kube-system logs daemonset/kata-lab-template-init -c initialize
```

- **Classe/rótulo do v2 ausente:** o registro deve preceder a criação do pool. Não forje rótulos nem crie uma RuntimeClass sintética para contornar a elegibilidade. Verifique a liberação e crie um pool elegível novo.
- **Imagem de nó antiga:** escolha uma região com a liberação necessária ou atualize/recrie um pool elegível conforme o Microsoft Learn. Atualizações de imagem não corrigem retroativamente pools criados antes do registro do recurso.
- **Pods Pending:** inspecione cota, CPU/memória, taints e overhead do runtime. Não reduza as requisições às cegas; guests com template continuam com 2 GiB.
- **Falhas de imagem/inicializador:** verifique o egress dos nós para Docker Hub, MCR, o registro do Kubernetes e os repositórios de pacotes do Azure Linux.
- **Permissão negada no inicializador:** inspecione a admissão/política do Azure; não desative a política de segurança de todo o cluster para contorná-la. Use um laboratório dedicado e permitido.
- **Erro de template incompleto no inicializador:** inspecione manualmente ou recrie o laboratório descartável; o script nunca remove arquivos de template do host.
- **Rede bloqueada:** é deliberado; o ingress/egress do sandbox é negado. Não remova a política para executar código gerado arbitrário contra serviços reais.

`Verify`, `RunDemo`, `RunScenarios`, `Benchmark` e `Smoke` pedem confirmação antes de substituir/apagar os pods rotulados do próprio laboratório. Não execute esses comandos de forma concorrente nem coloque cargas de trabalho não relacionadas neste laboratório.

## 7. Limpar

```powershell
azd down
```

O hook `predown` verifica o token de propriedade do grupo de recursos e a tag do ambiente azd antes de pedir aprovação; então o azd apaga **todo o grupo de recursos dedicado do laboratório**. O AKS remove os recursos gerenciados dos nós durante a exclusão. Não coloque outros recursos no grupo do laboratório. Verifique a exclusão no Azure se uma operação for interrompida ou falhar. `.\scripts\ps1\lab.ps1 -Action Cleanup` e `bash scripts/bash/lab.sh cleanup` delegam ao `azd down` para o ambiente registrado.

Os resultados locais e a configuração do ambiente azd são mantidos. O registro do preview/provedor em toda a assinatura é mantido de propósito porque outros usuários/recursos podem depender dele. O kubeconfig e o estado são removidos pelo `postdown` somente depois de confirmar que o grupo não existe mais. Se o hook preprovision falhou antes de o ARM criar os metadados da implantação e o `azd down` não encontra uma implantação, mantenha o estado e inspecione o grupo no Azure antes de qualquer recuperação manual; nunca apague um grupo não verificado.

## Situação da validação

Execute as verificações PowerShell sem dependências, sem contatar o Azure:

```powershell
.\scripts\ps1\test-offline.ps1
python -B -m unittest discover -s tests -p "test_*.py" -v
```

```bash
bash scripts/bash/test-offline.sh
python3 -B -m unittest discover -s tests -p "test_*.py" -v
```

Elas simulam com mocks todos os comandos externos e cobrem preflight, campos opcionais da API omitidos, `-WhatIf` da implantação, repasse de parâmetros do azd, reprovisionamento, proteções de propriedade/ambiente, limpeza, versões mínimas e propagação de erros de comandos nativos. Não exigem nenhum estado de implantação local existente. A suíte PowerShell também funciona enquanto existe um laboratório real: ela detecta `.lab\state.json` e se reexecuta a partir de uma cópia temporária limpa, de modo que o seu estado, kubeconfig e resultados reais nunca são tocados.

As duas suítes também executam as cargas Python reais por um transporte Kubernetes simulado e cobrem o bootstrap de contexto na primeira execução (incluindo uma assinatura padrão que nega a leitura de grupos de recursos), as ações `Subscriptions`, `Status`, `Compare` e `Smoke`, a seleção de benchmark `auto`/`cold`/`template`, a conferência dos resultados de referência (incluindo um valor esperado deliberadamente errado que deve falhar) e **os dois formatos de saída do dry-run do kubectl** (um objeto por documento nos kubectl mais novos, um `List` nos mais antigos), para que uma atualização do kubectl não quebre silenciosamente de novo o carregador do modelo de pod. As ações de experimento (`Security`, `BlastRadius`, `Concurrency`, `Memory`, `ColdRepeat`, `Capacity`, `AgentLoop`, `Stop`, `Start`) rodam pelo módulo Python compartilhado contra um `kubectl`/`az` falso embutido ([demo/fake_tools.py](../demo/fake_tools.py), ativado com `LAB_FAKE_TOOLS=1`), incluindo recusas de aprovação, o pool de nós temporário sempre sendo apagado, um pod Kata privilegiado que conseguiu ler o disco do host fazendo a execução falhar e o provedor compatível com OpenAI testado contra um servidor falso local. Mocks não encontram problemas de cluster real: rodar o `smoke` em Bash contra o cluster real encontrou um bug de CRLF no laço de nomes de fluxo (um `jq` do Windows imprimindo CRLF) que nenhum mock havia pegado, e rodar os experimentos de verdade descobriu que o `az` precisa ser resolvido com `shutil.which` no Windows.

As verificações PowerShell também exercitam, com mocks, as cinco seleções de fluxo, a criação de pods Kata novos, a exportação de entrada/relatório, a execução de um único fluxo e a retenção de pods com falha. Os testes Python executam as cinco funções reais de processamento e os caminhos da CLI contra as expectativas dos fixtures e casos de borda, verificam que [demo/expected.json](../demo/expected.json) corresponde aos relatórios reais e testam o gerador do dashboard (relatórios reais de fluxo na entrada; escape de HTML, sem scripts nem requisições externas, sem ID de assinatura nem token de propriedade, tratamento adequado de resultados ausentes e um smoke com falha exibido como falha). Nenhum recurso do Azure nem sistema de negócio real é contatado por nenhuma das suítes de teste.

O [.github/workflows/offline-tests.yml](../.github/workflows/offline-tests.yml) executa os testes Python mais a suíte PowerShell e um build do Bicep no Windows, e os testes Python mais a suíte Bash no Ubuntu, a cada push e pull request. A primeira execução no GitHub passou nos dois runners.

No Linux/macOS, `bash scripts/bash/test-offline.sh` verifica o ciclo de vida nativo em Bash e executa as cinco cargas Python reais por um transporte Kubernetes simulado em uma área de trabalho temporária. Também verifica a rejeição de contexto/propriedade, o estado de nova tentativa, a retenção em caso de falha, a proteção do template/linha de base fria e a limpeza. As chamadas à nuvem são interceptadas; os arquivos temporários são removidos ao sair.

A validação local pode verificar a análise sintática do PowerShell, a estrutura dos manifestos Kubernetes e a tarefa de código determinística. **A capacidade regional real, a liberação do preview, a admissão da API, a execução em microVM, a aplicação de network policy e as melhorias medidas de inicialização exigem executar este laboratório no Azure.** Elas não são verificadas apenas por gerar os arquivos.

## Licença e contribuição

Distribuído sob a [licença MIT](../LICENSE). Veja o [CONTRIBUTING.md](../CONTRIBUTING.md) para as regras básicas (os dois shells permanecem equivalentes, sem fallbacks silenciosos, afirmações honestas) e o [SECURITY.md](../SECURITY.md) para relatar problemas e para o aviso sobre a etapa privilegiada.
