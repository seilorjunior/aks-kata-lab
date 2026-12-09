param clusterName string
param location string
param kubernetesVersion string
param vmSize string
param systemVmSize string
param tags object
param apiServerAuthorizedIpRanges array = []
@description('Monthly budget in the billing currency; empty or 0 disables the alert.')
param budgetAmount string = ''
@description('Email notified at 80% actual and 100% forecast spend; required when a budget is set.')
param budgetContactEmail string = ''
@description('First day of the current month (UTC); set by the caller.')
param budgetStartDate string

var budgetLimit = empty(budgetAmount) ? 0 : int(budgetAmount)

resource budget 'Microsoft.Consumption/budgets@2023-05-01' = if (budgetLimit > 0 && !empty(budgetContactEmail)) {
  name: 'kata-lab-monthly'
  properties: {
    category: 'Cost'
    amount: budgetLimit
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStartDate
    }
    notifications: {
      actual80: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: [
          budgetContactEmail
        ]
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: [
          budgetContactEmail
        ]
      }
    }
  }
}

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
    apiServerAccessProfile: {
      authorizedIPRanges: apiServerAuthorizedIpRanges
    }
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
        vmSize: systemVmSize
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
