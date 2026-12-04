param clusterName string
param location string
param kubernetesVersion string
param vmSize string
param tags object

resource cluster 'Microsoft.ContainerService/managedClusters@2025-10-01' = {
  name: clusterName
  location: location
  tags: tags
  sku: {
    name: 'Base'
    tier: 'Free'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    dnsPrefix: clusterName
    kubernetesVersion: kubernetesVersion
    enableRBAC: true
    oidcIssuerProfile: {
      enabled: true
    }
    securityProfile: {
      workloadIdentity: {
        enabled: true
      }
    }
    networkProfile: {
      networkPlugin: 'azure'
      networkPluginMode: 'overlay'
      networkDataplane: 'cilium'
      networkPolicy: 'cilium'
      loadBalancerSku: 'standard'
      outboundType: 'loadBalancer'
    }
    agentPoolProfiles: [
      {
        name: 'system'
        count: 1
        vmSize: vmSize
        osType: 'Linux'
        osSKU: 'AzureLinux'
        mode: 'System'
        type: 'VirtualMachineScaleSets'
      }
    ]
  }
}

resource kata 'Microsoft.ContainerService/managedClusters/agentPools@2025-10-01' = {
  parent: cluster
  name: 'kata'
  properties: {
    count: 1
    vmSize: vmSize
    osType: 'Linux'
    osSKU: 'AzureLinux'
    mode: 'User'
    type: 'VirtualMachineScaleSets'
    orchestratorVersion: kubernetesVersion
    workloadRuntime: 'KataVmIsolation'
    nodeTaints: [
      'kata-lab=true:NoSchedule'
    ]
  }
}

output clusterName string = cluster.name
