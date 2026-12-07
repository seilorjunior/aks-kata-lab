targetScope = 'resourceGroup'

param accountName string
param location string
param tags object
param deploymentName string
param modelName string
param modelVersion string
param skuName string
param capacity int
param disableLocalAuth bool

resource foundryAccount 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: accountName
  location: location
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  tags: tags
  properties: {
    allowProjectManagement: true
    customSubDomainName: accountName
    disableLocalAuth: disableLocalAuth
    publicNetworkAccess: 'Enabled'
  }
}

resource foundryProject 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundryAccount
  name: 'kata-agent-evaluation'
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: 'AKS Kata Lab'
    description: 'Project for synthetic AKS agent evaluation.'
  }
}

resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: foundryAccount
  name: deploymentName
  sku: {
    name: skuName
    capacity: capacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
  }
}

output accountName string = foundryAccount.name
output projectName string = foundryProject.name
output deploymentName string = modelDeployment.name
output modelName string = modelName
