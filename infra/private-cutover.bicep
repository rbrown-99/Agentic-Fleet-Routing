targetScope = 'resourceGroup'

@description('Azure region for the parallel Container Apps environment and private endpoints.')
param location string = resourceGroup().location

@description('Azure Managed Redis region. West US 2 currently fails placement for this subscription.')
param redisLocation string = 'westus3'

@description('Existing resource-name prefix in fleet-routing-rg.')
@minLength(5)
param existingPrefix string = 'fleetrouting'

@description('Prefix for additive private-network resources.')
param privatePrefix string = 'fleetrouting-private'

@description('Immutable backend image in the existing ACR.')
param backendImage string

@description('Immutable MCP image in the existing ACR.')
param mcpImage string

@description('Existing Microsoft Foundry resource group.')
param foundryResourceGroupName string = 'RBE-Foundry-RG'

@description('Existing Microsoft Foundry AIServices account.')
param foundryAccountName string = 'fleet-foundry-account'

@description('Shared secret for the EasyAuth-excluded private MCP callback path. Rotates on each deployment unless explicitly supplied.')
@secure()
param internalApiKey string = newGuid()

@description('Static Web Apps host authorized by the linked-backend provider.')
param staticWebAppHostName string = 'example-fleet-routing.azurestaticapps.net'

@description('Existing Foundry account endpoint.')
param foundryEndpoint string = 'https://fleet-foundry-account.cognitiveservices.azure.com/'

@description('Keep ACR public during build and cutover validation; set true only after private pulls are proven.')
param closeAcrPublicAccess bool = false

@description('Keep Managed Redis public until its private endpoint is proven; set true before SWA cutover.')
param closeRedisPublicAccess bool = false

@description('Tags for additive resources.')
param tags object = {
  workload: 'acme-routing-demo'
  environment: 'demo-private'
}

var acrName = '${existingPrefix}acr'
var storageName = '${take(existingPrefix, 22)}sa'
var keyVaultName = '${take(existingPrefix, 21)}-kv'
var cosmosName = '${existingPrefix}-cosmos'
var mapsName = '${existingPrefix}-maps'
var logAnalyticsName = '${existingPrefix}-law'
var appInsightsName = '${existingPrefix}-appi'
var redisName = '${existingPrefix}-redis'
var redisPort = 10000
var environmentName = '${privatePrefix}-cae'
var backendAppName = '${privatePrefix}-backend'
var mcpAppName = '${privatePrefix}-mcp'
var foundryId = resourceId(foundryResourceGroupName, 'Microsoft.CognitiveServices/accounts', foundryAccountName)
var cosmosDataContributorRoleId = '00000000-0000-0000-0000-000000000002'

resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

// ACR Private Link requires Premium. Public access stays enabled through the
// parallel cutover so GitHub-hosted ACR builds and the old environment remain
// viable until private image pulls have been proven.
resource acr 'Microsoft.ContainerRegistry/registries@2023-11-01-preview' = {
  name: acrName
  location: location
  tags: tags
  sku: { name: 'Premium' }
  properties: {
    adminUserEnabled: true
    publicNetworkAccess: closeAcrPublicAccess ? 'Disabled' : 'Enabled'
    networkRuleSet: {
      defaultAction: 'Deny'
    }
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageName
}

resource storageBlob 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}

// Screenshots and documents attached to Questions-tab answers (private).
resource questionAttachmentsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: storageBlob
  name: 'question-attachments'
  properties: { publicAccess: 'None' }
}

var storageBlobDataContributorRoleId = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'

resource keyVault 'Microsoft.KeyVault/vaults@2024-04-01-preview' existing = {
  name: keyVaultName
}

resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' existing = {
  name: cosmosName
}

resource cosmosRouting 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' existing = {
  parent: cosmos
  name: 'routing'
}

// Questions-tab answers; also declared in main.bicep so either template creates it.
resource questionResponses 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: cosmosRouting
  name: 'question_responses'
  properties: {
    resource: {
      id: 'question_responses'
      partitionKey: { paths: [ '/question_id' ], kind: 'Hash' }
    }
  }
}

resource maps 'Microsoft.Maps/accounts@2024-01-01-preview' existing = {
  name: mapsName
}

resource redis 'Microsoft.Cache/redisEnterprise@2025-07-01' = {
  name: redisName
  location: redisLocation
  tags: tags
  sku: {
    name: 'Balanced_B0'
  }
  properties: {
    encryption: {}
    highAvailability: 'Disabled'
    minimumTlsVersion: '1.2'
    publicNetworkAccess: closeRedisPublicAccess ? 'Disabled' : 'Enabled'
  }
}

resource redisDatabase 'Microsoft.Cache/redisEnterprise/databases@2025-07-01' = {
  parent: redis
  name: 'default'
  properties: {
    accessKeysAuthentication: 'Enabled'
    clientProtocol: 'Encrypted'
    clusteringPolicy: 'EnterpriseCluster'
    evictionPolicy: 'AllKeysLRU'
    port: redisPort
  }
}

var redisConnectionString = 'rediss://:${uriComponent(redisDatabase.listKeys().primaryKey)}@${redis.properties.hostName}:${redisPort}/0'

module network 'modules/network.bicep' = {
  name: '${privatePrefix}-network-deployment'
  params: {
    namePrefix: privatePrefix
    location: location
    tags: tags
    vnetAddressPrefix: '10.40.0.0/16'
    acaInfraSubnetPrefix: '10.40.0.0/23'
    privateEndpointSubnetPrefix: '10.40.4.0/27'
  }
}

module environment 'modules/container-apps-env.bicep' = {
  name: '${privatePrefix}-cae-deployment'
  params: {
    name: environmentName
    location: location
    tags: tags
    lawCustomerId: law.properties.customerId
    lawSharedKey: law.listKeys().primarySharedKey
    infraSubnetId: network.outputs.acaInfraSubnetId
    internalLoadBalancer: false
  }
}

module privateEndpoints 'modules/private-endpoints.bicep' = {
  name: '${privatePrefix}-pe-deployment'
  params: {
    namePrefix: privatePrefix
    location: location
    tags: tags
    vnetId: network.outputs.vnetId
    peSubnetId: network.outputs.privateEndpointSubnetId
    acrId: acr.id
    cosmosId: cosmos.id
    keyVaultId: keyVault.id
    storageId: storage.id
    cognitiveServicesId: foundryId
    managedRedisId: redis.id
  }
}

resource backend 'Microsoft.App/containerApps@2024-03-01' = {
  name: backendAppName
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: environment.outputs.id
    configuration: {
      activeRevisionsMode: 'Single'
      dapr: {
        enabled: true
        appId: backendAppName
        appPort: 8000
        appProtocol: 'http'
      }
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        stickySessions: { affinity: 'sticky' }
        corsPolicy: {
          allowedOrigins: [
            'https://example-fleet-routing.azurestaticapps.net'
            'http://localhost:5173'
            'http://localhost:4173'
          ]
          allowedMethods: [ '*' ]
          allowedHeaders: [ '*' ]
          allowCredentials: false
          maxAge: 3600
        }
      }
      registries: [
        {
          server: acr.properties.loginServer
          username: acr.listCredentials().username
          passwordSecretRef: 'acr-pwd'
        }
      ]
      secrets: [
        {
          name: 'acr-pwd'
          value: acr.listCredentials().passwords[0].value
        }
        {
          name: 'redis-url'
          value: redisConnectionString
        }
        {
          name: 'internal-api-key'
          value: internalApiKey
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'backend'
          image: backendImage
          // Four CPUs: a Thorough search runs the standard start and three others at once, one core each. Salt Lake City asks for
          // eight starts: the other four run in a second wave once the standard start has finished (Denver keeps four, in its profile).
          resources: { cpu: 4, memory: '8Gi' }
          env: [
            { name: 'SEARCH_EFFORT', value: 'thorough' }
            { name: 'SEARCH_STARTS', value: '8' }
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
            { name: 'AZURE_MAPS_KEY', value: maps.listKeys().primaryKey }
            { name: 'ALLOW_BILLABLE_AZURE_MAPS', value: 'true' }
            { name: 'AZURE_MAPS_MONTHLY_TRANSACTION_LIMIT', value: '100000' }
            { name: 'REQUIRE_AZURE_MAPS', value: 'true' }
            { name: 'CORS_ORIGINS', value: 'https://example-fleet-routing.azurestaticapps.net,http://localhost:5173,http://localhost:4173' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DATABASE', value: 'routing' }
            { name: 'QUESTION_ATTACHMENTS_ACCOUNT_URL', value: storage.properties.primaryEndpoints.blob }
            { name: 'REDIS_URL', secretRef: 'redis-url' }
            { name: 'INTERNAL_API_KEY', secretRef: 'internal-api-key' }
            { name: 'AZURE_OPENAI_ENDPOINT', value: foundryEndpoint }
            { name: 'AZURE_OPENAI_DEPLOYMENT', value: 'gpt-6.1-terra' }
            { name: 'AZURE_OPENAI_APPROVED_DEPLOYMENTS', value: 'gpt-6.1-terra,gpt-6-luna,gpt-5.6-terra' }
            { name: 'AZURE_OPENAI_API_VERSION', value: 'preview' }
            { name: 'MCP_CHAT_MODE', value: 'agent' }
            { name: 'R_MCP_INPROCESS', value: 'true' }
            { name: 'R_MCP_URL', value: 'http://${mcpAppName}/mcp' }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
  dependsOn: [ privateEndpoints ]
}

resource mcp 'Microsoft.App/containerApps@2024-03-01' = {
  name: mcpAppName
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: environment.outputs.id
    configuration: {
      activeRevisionsMode: 'Single'
      dapr: {
        enabled: true
        appId: mcpAppName
        appPort: 8080
        appProtocol: 'http'
      }
      ingress: {
        // Internal only: the backend calls http://<app>/mcp inside the environment, and the
        // server has no inbound authentication of its own.
        external: false
        targetPort: 8080
        transport: 'auto'
      }
      registries: [
        {
          server: acr.properties.loginServer
          username: acr.listCredentials().username
          passwordSecretRef: 'acr-pwd'
        }
      ]
      secrets: [
        {
          name: 'acr-pwd'
          value: acr.listCredentials().passwords[0].value
        }
        {
          name: 'internal-api-key'
          value: internalApiKey
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: mcpImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
            { name: 'BACKEND_URL', value: 'http://localhost:3500/v1.0/invoke/${backendAppName}/method/internal' }
            { name: 'INTERNAL_API_KEY', secretRef: 'internal-api-key' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DATABASE', value: 'routing' }
          ]
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 2 }
    }
  }
  dependsOn: [ privateEndpoints ]
}

resource backendAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = {
  parent: backend
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      excludedPaths: []
    }
    identityProviders: {
      azureStaticWebApps: {
        enabled: true
        registration: { clientId: staticWebAppHostName }
      }
    }
  }
}

resource backendCosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, backend.id, 'data-contributor')
  properties: {
    principalId: backend.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    scope: cosmos.id
  }
}

resource backendAttachmentsRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: questionAttachmentsContainer
  name: guid(questionAttachmentsContainer.id, backend.id, storageBlobDataContributorRoleId)
  properties: {
    principalId: backend.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributorRoleId)
  }
}

resource mcpCosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, mcp.id, 'data-contributor')
  properties: {
    principalId: mcp.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    scope: cosmos.id
  }
}

module backendFoundryRole 'modules/foundry-role.bicep' = {
  name: '${privatePrefix}-foundry-role'
  scope: resourceGroup(foundryResourceGroupName)
  params: {
    accountName: foundryAccountName
    principalId: backend.identity.principalId
  }
}

output environmentName string = environment.outputs.name
output vnetName string = network.outputs.vnetName
output backendAppName string = backend.name
output backendUrl string = 'https://${backend.properties.configuration.ingress.fqdn}'
output mcpAppName string = mcp.name
output mcpUrl string = 'https://${mcp.properties.configuration.ingress.fqdn}'
output redisName string = redis.name
output acrPublicAccessClosed bool = closeAcrPublicAccess
output redisPublicAccessClosed bool = closeRedisPublicAccess
