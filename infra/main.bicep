targetScope = 'subscription'

param environmentName string
param location string
param resourceGroupName string
param clusterName string
param kubernetesVersion string
param vmSize string
@minLength(1)
param ownershipToken string

var tags = {
  'azd-env-name': environmentName
  purpose: 'kata-v2-lab'
  kataLabOwner: ownershipToken
}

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
    tags: tags
  }
}

output AZURE_RESOURCE_GROUP string = resourceGroup.name
output AZURE_AKS_CLUSTER_NAME string = aks.outputs.clusterName
