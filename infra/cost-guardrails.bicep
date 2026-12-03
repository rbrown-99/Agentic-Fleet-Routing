targetScope = 'resourceGroup'

@description('Existing Azure Maps account to monitor.')
param mapsAccountName string = 'fleetrouting-maps'

@description('Existing action group resource group.')
param actionGroupResourceGroupName string = 'Default-ActivityLogAlerts'

@description('Existing action group that notifies the subscription owner.')
param actionGroupName string = 'AGOwner'

resource maps 'Microsoft.Maps/accounts@2024-01-01-preview' existing = {
  name: mapsAccountName
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' existing = {
  scope: resourceGroup(actionGroupResourceGroupName)
  name: actionGroupName
}

resource mapsCellsWarning 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: '${mapsAccountName}-routing-cells-warning'
  location: 'global'
  properties: {
    description: 'Azure Maps Route Matrix exceeded 8,000 cells in the last 24 hours.'
    severity: 2
    enabled: true
    scopes: [maps.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'P1D'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'RouteMatrixCellsWarning'
          metricName: 'Usage'
          metricNamespace: 'Microsoft.Maps/accounts'
          operator: 'GreaterThan'
          threshold: 30000
          timeAggregation: 'Count'
          dimensions: [
            {
              name: 'ApiName'
              operator: 'Include'
              values: ['RouteMatrix.PostRouteMatrix-Cells']
            }
          ]
          skipMetricValidation: false
        }
      ]
    }
    autoMitigate: true
    targetResourceType: 'Microsoft.Maps/accounts'
    targetResourceRegion: 'global'
    actions: [
      {
        actionGroupId: actionGroup.id
        webHookProperties: {}
      }
    ]
  }
}

resource mapsCellsCritical 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: '${mapsAccountName}-routing-cells-critical'
  location: 'global'
  properties: {
    description: 'Azure Maps Route Matrix exceeded 16,000 cells in the last 24 hours.'
    severity: 1
    enabled: true
    scopes: [maps.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'P1D'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'RouteMatrixCellsCritical'
          metricName: 'Usage'
          metricNamespace: 'Microsoft.Maps/accounts'
          operator: 'GreaterThan'
          threshold: 75000
          timeAggregation: 'Count'
          dimensions: [
            {
              name: 'ApiName'
              operator: 'Include'
              values: ['RouteMatrix.PostRouteMatrix-Cells']
            }
          ]
          skipMetricValidation: false
        }
      ]
    }
    autoMitigate: true
    targetResourceType: 'Microsoft.Maps/accounts'
    targetResourceRegion: 'global'
    actions: [
      {
        actionGroupId: actionGroup.id
        webHookProperties: {}
      }
    ]
  }
}

output warningAlertName string = mapsCellsWarning.name
output criticalAlertName string = mapsCellsCritical.name
