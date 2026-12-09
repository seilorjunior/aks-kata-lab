targetScope = 'subscription'

param environmentName string
param location string
param resourceGroupName string
param clusterName string
param kubernetesVersion string
param vmSize string
param systemVmSize string = 'Standard_D2ads_v6'
param apiServerAuthorizedIpRangesJson string = '[]'
param allowUnrestrictedApiServer string = ''
@minLength(1)
param ownershipToken string
@description('Optional nonnegative monthly budget (number as text). Positive amounts require a contact email; empty or 0 disables the alert.')
param budgetAmount string = ''
@description('Email for budget alerts. Set with azd env set KATA_BUDGET_EMAIL; never commit it.')
param budgetContactEmail string = ''
param budgetStartDate string = utcNow('yyyy-MM-01')
@description('Set to true to provision a Foundry-capable AI Services account and model deployment; empty/false leaves it disabled.')
param foundryEnabled string = ''
@description('Optional deployed model name; defaults to gpt-4o-mini when Foundry is enabled.')
param foundryModelName string = ''
@description('Optional model version; defaults to 2024-07-18 when Foundry is enabled.')
param foundryModelVersion string = ''
@description('Optional model deployment SKU; defaults to GlobalStandard when Foundry is enabled.')
param foundrySkuName string = ''
@description('Optional model deployment capacity; defaults to 1 when Foundry is enabled.')
param foundryCapacity string = ''
@description('Set to true to disable API-key authentication and require Entra ID.')
param foundryDisableLocalAuth string = ''

var tags = {
  'azd-env-name': environmentName
  purpose: 'kata-v2-lab'
  kataLabOwner: ownershipToken
}
var apiServerAuthorizedIpRanges = json(apiServerAuthorizedIpRangesJson)
var budgetLimit = empty(budgetAmount) ? 0 : int(budgetAmount)
var deployFoundry = toLower(foundryEnabled) == 'true'
var selectedFoundryModelName = empty(foundryModelName) ? 'gpt-4o-mini' : foundryModelName
var selectedFoundryModelVersion = empty(foundryModelVersion) ? '2024-07-18' : foundryModelVersion
var selectedFoundrySkuName = empty(foundrySkuName) ? 'GlobalStandard' : foundrySkuName
var selectedFoundryCapacity = empty(foundryCapacity) ? 1 : int(foundryCapacity)
var disableFoundryLocalAuth = toLower(foundryDisableLocalAuth) == 'true'
var foundryAccountName = 'katafoundry${uniqueString(subscription().id, resourceGroupName)}'

assert apiServerAccessConfigured = length(apiServerAuthorizedIpRanges) > 0 || toLower(allowUnrestrictedApiServer) == 'true'
assert unrestrictedApiServerValid = empty(allowUnrestrictedApiServer) || contains(['true', 'false'], toLower(allowUnrestrictedApiServer))
assert budgetAmountNonnegative = budgetLimit >= 0
assert budgetEmailRequired = budgetLimit == 0 || !empty(budgetContactEmail)
assert foundryEnabledValid = empty(foundryEnabled) || contains(['true', 'false'], toLower(foundryEnabled))
assert foundryLocalAuthValid = empty(foundryDisableLocalAuth) || contains(['true', 'false'], toLower(foundryDisableLocalAuth))
assert foundrySkuAllowed = !deployFoundry || selectedFoundrySkuName == 'GlobalStandard'
assert foundryCapacityRange = !deployFoundry || (selectedFoundryCapacity >= 1 && selectedFoundryCapacity <= 10)

resource resourceGroup 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: tags
}

module aks './aks.bicep' = {
  name: 'kata-lab-cluster'
  scope: resourceGroup
  params: {
    clusterName: clusterName
    location: location
    kubernetesVersion: kubernetesVersion
    vmSize: vmSize
    systemVmSize: systemVmSize
    apiServerAuthorizedIpRanges: apiServerAuthorizedIpRanges
    tags: tags
    budgetAmount: budgetAmount
    budgetContactEmail: budgetContactEmail
    budgetStartDate: budgetStartDate
  }
}

module foundry './foundry.bicep' = if (deployFoundry) {
  name: 'kata-lab-foundry'
  scope: resourceGroup
  params: {
    accountName: foundryAccountName
    location: location
    tags: tags
    deploymentName: 'kata-chat'
    modelName: selectedFoundryModelName
    modelVersion: selectedFoundryModelVersion
    skuName: selectedFoundrySkuName
    capacity: selectedFoundryCapacity
    disableLocalAuth: disableFoundryLocalAuth
  }
}

output AZURE_RESOURCE_GROUP string = resourceGroup.name
output AZURE_AKS_CLUSTER_NAME string = aks.outputs.clusterName
output AZURE_FOUNDRY_ACCOUNT_NAME string = deployFoundry ? foundry.outputs.accountName : ''
output AZURE_FOUNDRY_PROJECT_NAME string = deployFoundry ? foundry.outputs.projectName : ''
output AZURE_FOUNDRY_DEPLOYMENT_NAME string = deployFoundry ? foundry.outputs.deploymentName : ''
output AZURE_FOUNDRY_MODEL_NAME string = deployFoundry ? foundry.outputs.modelName : ''
