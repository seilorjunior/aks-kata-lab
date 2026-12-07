targetScope = 'subscription'

param environmentName string
param location string
param resourceGroupName string
param clusterName string
param kubernetesVersion string
param vmSize string
param apiServerAuthorizedIpRangesJson string = '[]'
param allowUnrestrictedApiServer bool = false
@minLength(1)
param ownershipToken string
@description('Optional nonnegative monthly budget (number as text). Positive amounts require a contact email; empty or 0 disables the alert.')
param budgetAmount string = ''
@description('Email for budget alerts. Set with azd env set KATA_BUDGET_EMAIL; never commit it.')
param budgetContactEmail string = ''
param budgetStartDate string = utcNow('yyyy-MM-01')

var tags = {
  'azd-env-name': environmentName
  purpose: 'kata-v2-lab'
  kataLabOwner: ownershipToken
}
var apiServerAuthorizedIpRanges = json(apiServerAuthorizedIpRangesJson)
var budgetLimit = empty(budgetAmount) ? 0 : int(budgetAmount)

assert apiServerAccessConfigured = length(apiServerAuthorizedIpRanges) > 0 || allowUnrestrictedApiServer
assert budgetAmountNonnegative = budgetLimit >= 0
assert budgetEmailRequired = budgetLimit == 0 || !empty(budgetContactEmail)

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
    apiServerAuthorizedIpRanges: apiServerAuthorizedIpRanges
    tags: tags
    budgetAmount: budgetAmount
    budgetContactEmail: budgetContactEmail
    budgetStartDate: budgetStartDate
  }
}

output AZURE_RESOURCE_GROUP string = resourceGroup.name
output AZURE_AKS_CLUSTER_NAME string = aks.outputs.clusterName
