// Agentic Fleet Routing — demo + customer-managed infrastructure.
//
// Always deploys:
//   * Log Analytics + App Insights
//   * Azure Container Registry (backend + MCP server images)
//   * Container Apps env + 2 Container Apps (backend, mcp-server)
//   * Storage Account + Blob container (raw uploads)
//   * Cosmos DB (serverless, SQL API) — purchase orders, optimization runs, sessions
//   * Key Vault
//   * Static Web App (frontend)
//   * Azure Maps account
//   * Optional Azure OpenAI deployment
//
// When `enablePrivateNetwork = true`:
//   * Deploys a VNet (/16) with two subnets (ACA infra /23 + PE /27)
//   * Container Apps env is VNet-injected (internal LB if requested)
//   * ACR, Cosmos, KV, Storage (blob), AOAI are reached via Private Endpoint
//     and the corresponding privatelink.* DNS zones are linked to the VNet
//   * Public network access on those resources is set to Disabled
//
// Default false so the MS-hosted demo footprint is unchanged.

@minLength(3)
@maxLength(11)
param namePrefix string = 'fleetrouting'

@description('Azure region for all resources.')
param location string = resourceGroup().location

@description('Tags applied to all resources.')
param tags object = {
  workload: 'acme-routing-demo'
  environment: 'demo'
}

@description('Set true to provision Azure OpenAI (gpt-6.1-terra). Subscription must be enabled.')
param deployOpenAI bool = false

@description('Azure OpenAI deployment alias used by the dispatcher copilot and the architecture agent.')
param openAiDeploymentName string = 'gpt-6.1-terra'

@description('Azure OpenAI model name to deploy when deployOpenAI = true.')
param openAiModelName string = 'gpt-6.1-terra'

@description('Azure OpenAI model version (must match an available version for the chosen model).')
param openAiModelVersion string = '2026-10-26'

@description('TPM capacity for the deployment in thousands (GlobalStandard units). An architecture-agent question sends about 29K prompt tokens.')
param openAiCapacity int = 300

@description('Container image for backend, e.g. <acr-login-server>/backend:latest. Leave empty to deploy a placeholder image.')
param backendImage string = ''

@description('Container image for MCP server. Leave empty to deploy a placeholder image.')
param mcpImage string = ''

@description('Run the legacy public backend and MCP apps. Keep false while the private path is active; set true for public rollback.')
param enableLegacyApps bool = false

@description('Deploy customer-managed networking (VNet + PEs + DNS). Default false for the public demo.')
param enablePrivateNetwork bool = false

@description('When private networking is enabled, also make Container Apps ingress internal-only.')
param useInternalIngress bool = false

@description('CIDR block for the VNet (private networking only).')
param vnetAddressPrefix string = '10.40.0.0/16'

@description('CIDR for the Container Apps infra subnet (private networking only).')
param acaInfraSubnetPrefix string = '10.40.0.0/23'

@description('CIDR for the Private Endpoints subnet (private networking only).')
param privateEndpointSubnetPrefix string = '10.40.4.0/27'

var uniqueSuffix = uniqueString(resourceGroup().id)
var resName = toLower('${namePrefix}${uniqueSuffix}')

// ------------------ Networking (optional) ------------------
module network 'modules/network.bicep' = if (enablePrivateNetwork) {
  name: '${resName}-network'
  params: {
    namePrefix: resName
    location: location
    tags: tags
    vnetAddressPrefix: vnetAddressPrefix
    acaInfraSubnetPrefix: acaInfraSubnetPrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
  }
}

// ------------------ Observability ------------------
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${resName}-law'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: '${resName}-appi'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
  }
}

// ------------------ ACR ------------------
resource acr 'Microsoft.ContainerRegistry/registries@2023-11-01-preview' = {
  name: '${resName}acr'
  location: location
  tags: tags
  sku: { name: enablePrivateNetwork ? 'Premium' : 'Basic' }  // PE requires Premium
  properties: {
    adminUserEnabled: true
    publicNetworkAccess: enablePrivateNetwork ? 'Disabled' : 'Enabled'
  }
}

// ------------------ Storage ------------------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: '${take(resName, 22)}sa'
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    publicNetworkAccess: enablePrivateNetwork ? 'Disabled' : 'Enabled'
  }
}

resource blobsvc 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource uploadsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobsvc
  name: 'uploads'
}

// Screenshots and documents attached to Questions-tab answers. Private; the
// backend reads and writes them with its managed identity (role below).
resource questionAttachmentsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobsvc
  name: 'question-attachments'
  properties: { publicAccess: 'None' }
}

var storageBlobDataContributorRoleId = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'

// ------------------ Key Vault ------------------
resource kv 'Microsoft.KeyVault/vaults@2024-04-01-preview' = {
  name: '${take(resName, 21)}-kv'
  location: location
  tags: tags
  properties: {
    sku: { family: 'A', name: 'standard' }
    tenantId: subscription().tenantId
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: enablePrivateNetwork ? 'Disabled' : 'Enabled'
  }
}

// ------------------ Azure Maps ------------------
resource maps 'Microsoft.Maps/accounts@2024-01-01-preview' = {
  name: '${resName}-maps'
  location: 'global'
  tags: tags
  sku: { name: 'G2' }
  kind: 'Gen2'
  properties: {
    disableLocalAuth: false
  }
}

// ------------------ Cosmos DB (serverless, SQL API) ------------------
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: '${resName}-cosmos'
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    capabilities: [
      { name: 'EnableServerless' }
    ]
    consistencyPolicy: {
      defaultConsistencyLevel: 'Session'
    }
    disableLocalAuth: false
    // Either way the steady state is Disabled:
    //   * customer-managed (enablePrivateNetwork=true)  -> PE only
    //   * MS-hosted demo in MCAPS sub                   -> Disabled (governance
    //     job disables public access overnight; see docs/architecture-handbook.md 5.1).
    publicNetworkAccess: 'Disabled'
    networkAclBypass: 'AzureServices'
  }
}

resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmos
  name: 'routing'
  properties: {
    resource: { id: 'routing' }
  }
}

var cosmosContainers = [
  { name: 'purchase_orders',   pk: '/store_code' }
  { name: 'optimization_runs', pk: '/session_id' }
  { name: 'sessions',          pk: '/session_id' }
  { name: 'question_responses', pk: '/question_id' }
]

resource cosmosColls 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = [for c in cosmosContainers: {
  parent: cosmosDb
  name: c.name
  properties: {
    resource: {
      id: c.name
      partitionKey: {
        paths: [ c.pk ]
        kind: 'Hash'
      }
      indexingPolicy: {
        indexingMode: 'consistent'
        automatic: true
        includedPaths: [ { path: '/*' } ]
        excludedPaths: [ { path: '/"_etag"/?' } ]
      }
    }
  }
}]

var cosmosDataContribRoleId = '00000000-0000-0000-0000-000000000002'

// ------------------ Azure Cache for Redis (session store) ------------------
// Backend optimization sessions live here so they survive replica restarts
// and are shared across every backend replica. Without this, an in-memory
// session created on replica A is invisible when the ingress routes a
// follow-up relay / reoptimize / chat call to replica B, and the user sees
// "session not found". Basic C0 is the smallest tier; move to Standard for a
// replicated cache + SLA in production.
//
// TLS 1.2 + access-key auth. In the public demo, publicNetworkAccess is
// Enabled. For enablePrivateNetwork deployments it is Disabled and the backend
// reaches Redis over a Private Endpoint (privatelink.redis.cache.windows.net,
// wired in the private-endpoints module) — which also makes the MCAPS midnight
// PNA policy a no-op, since private-link traffic is unaffected by the public-
// access toggle.
resource redis 'Microsoft.Cache/redis@2023-08-01' = {
  name: '${resName}-redis'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'Basic'
      family: 'C'
      capacity: 0
    }
    enableNonSslPort: false
    minimumTlsVersion: '1.2'
    publicNetworkAccess: enablePrivateNetwork ? 'Disabled' : 'Enabled'
  }
}

// redis-py / FastAPI read this. rediss:// = TLS on the SSL port (6380).
var redisConnString = 'rediss://:${redis.listKeys().primaryKey}@${redis.properties.hostName}:${redis.properties.sslPort}/0'

// ------------------ Container Apps env (via module) ------------------
module caeMod 'modules/container-apps-env.bicep' = {
  name: '${resName}-cae-mod'
  params: {
    name: '${resName}-cae'
    location: location
    tags: tags
    lawCustomerId: law.properties.customerId
    lawSharedKey: law.listKeys().primarySharedKey
    infraSubnetId: enablePrivateNetwork ? network!.outputs.acaInfraSubnetId : ''
    internalLoadBalancer: enablePrivateNetwork && useInternalIngress
  }
}

resource backend 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${resName}-backend'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: caeMod.outputs.id
    configuration: {
      ingress: enableLegacyApps ? {
        external: !useInternalIngress
        targetPort: 8000
        transport: 'auto'
        // Pin a client to one replica (affinity cookie). Belt-and-suspenders
        // alongside the Redis session store: Redis makes sessions shared, this
        // keeps a given conversation on one replica to cut cross-replica hops.
        stickySessions: {
          affinity: 'sticky'
        }
      } : null
      registries: empty(backendImage) ? [] : [
        {
          server: '${acr.name}.azurecr.io'
          username: acr.listCredentials().username
          passwordSecretRef: 'acr-pwd'
        }
      ]
      secrets: concat(
        [
          {
            name: 'redis-url'
            value: redisConnString
          }
        ],
        empty(backendImage) ? [] : [
          {
            name: 'acr-pwd'
            value: acr.listCredentials().passwords[0].value
          }
        ]
      )
    }
    template: {
      containers: [
        {
          name: 'backend'
          image: empty(backendImage) ? 'mcr.microsoft.com/azuredocs/aci-helloworld:latest' : backendImage
          resources: { cpu: 1, memory: '2Gi' }
          env: [
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appi.properties.ConnectionString }
            { name: 'AZURE_MAPS_KEY', value: maps.listKeys().primaryKey }
            { name: 'ALLOW_BILLABLE_AZURE_MAPS', value: 'true' }
            { name: 'AZURE_MAPS_MONTHLY_TRANSACTION_LIMIT', value: '100000' }
            { name: 'REQUIRE_AZURE_MAPS', value: 'true' }
            { name: 'CORS_ORIGINS', value: 'https://${swa.properties.defaultHostname},http://localhost:5173,http://localhost:4173' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DATABASE', value: cosmosDb.name }
            { name: 'QUESTION_ATTACHMENTS_ACCOUNT_URL', value: storage.properties.primaryEndpoints.blob }
            { name: 'REDIS_URL', secretRef: 'redis-url' }
            { name: 'AZURE_CLIENT_ID', value: '' } // system-assigned MI — leave blank, DefaultAzureCredential picks it up
          ]
        }
      ]
      // The private path is active, so the legacy rollback app stays parked.
      // A public rollback explicitly enables ingress and one warm replica.
      scale: { minReplicas: enableLegacyApps ? 1 : 0, maxReplicas: 3 }
    }
  }
}

resource backendCosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, backend.id, 'data-contrib')
  properties: {
    principalId: backend.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContribRoleId}'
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

// ------------------ MCP Server ------------------
resource mcp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${resName}-mcp'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: caeMod.outputs.id
    configuration: {
      ingress: enableLegacyApps ? {
        external: !useInternalIngress
        targetPort: 8080
        transport: 'auto'
      } : null
      registries: empty(mcpImage) ? [] : [
        {
          server: '${acr.name}.azurecr.io'
          username: acr.listCredentials().username
          passwordSecretRef: 'acr-pwd'
        }
      ]
      secrets: empty(mcpImage) ? [] : [
        {
          name: 'acr-pwd'
          value: acr.listCredentials().passwords[0].value
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: empty(mcpImage) ? 'mcr.microsoft.com/azuredocs/aci-helloworld:latest' : mcpImage
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appi.properties.ConnectionString }
            { name: 'BACKEND_URL', value: enableLegacyApps ? 'https://${backend.properties.configuration.ingress.fqdn}' : '' }
            { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
            { name: 'COSMOS_DATABASE', value: cosmosDb.name }
          ]
        }
      ]
      scale: { minReplicas: enableLegacyApps ? 1 : 0, maxReplicas: 2 }
    }
  }
}

resource mcpCosmosRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, mcp.id, 'data-contrib')
  properties: {
    principalId: mcp.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContribRoleId}'
    scope: cosmos.id
  }
}

// ------------------ Static Web App (frontend) ------------------
resource swa 'Microsoft.Web/staticSites@2023-12-01' = {
  name: '${resName}-swa'
  location: location
  tags: tags
  sku: { name: 'Free', tier: 'Free' }
  properties: {
    repositoryUrl: ''
    branch: ''
    buildProperties: {
      appLocation: 'frontend'
      outputLocation: 'dist'
    }
  }
}

// ------------------ Optional: Azure OpenAI ------------------
resource aoai 'Microsoft.CognitiveServices/accounts@2024-10-01' = if (deployOpenAI) {
  name: '${resName}-aoai'
  location: location
  tags: tags
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: '${resName}-aoai'
    publicNetworkAccess: enablePrivateNetwork ? 'Disabled' : 'Enabled'
    networkAcls: {
      defaultAction: enablePrivateNetwork ? 'Deny' : 'Allow'
      bypass: 'AzureServices'
      ipRules: []
      virtualNetworkRules: []
    }
  }
}

resource gpt5 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (deployOpenAI) {
  parent: aoai
  name: openAiDeploymentName
  sku: { name: 'GlobalStandard', capacity: openAiCapacity }
  properties: {
    model: { format: 'OpenAI', name: openAiModelName, version: openAiModelVersion }
  }
}

// ------------------ Private Endpoints (optional) ------------------
module pes 'modules/private-endpoints.bicep' = if (enablePrivateNetwork) {
  name: '${resName}-pes'
  params: {
    namePrefix: resName
    location: location
    tags: tags
    vnetId: network!.outputs.vnetId
    peSubnetId: network!.outputs.privateEndpointSubnetId
    acrId: acr.id
    cosmosId: cosmos.id
    keyVaultId: kv.id
    storageId: storage.id
    openAiId: deployOpenAI ? aoai!.id : ''
    redisId: redis.id
  }
}

output backendUrl string = enableLegacyApps ? 'https://${backend.properties.configuration.ingress.fqdn}' : ''
output mcpUrl string = enableLegacyApps ? 'https://${mcp.properties.configuration.ingress.fqdn}' : ''
output frontendUrl string = 'https://${swa.properties.defaultHostname}'
output appInsightsName string = appi.name
output acrLoginServer string = acr.properties.loginServer
output azureMapsAccount string = maps.name
output keyVaultName string = kv.name
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output cosmosDatabase string = cosmosDb.name
output swaName string = swa.name
output backendAppName string = backend.name
output mcpAppName string = mcp.name
output acrName string = acr.name
output privateNetworkEnabled bool = enablePrivateNetwork
output vnetName string = enablePrivateNetwork ? network!.outputs.vnetName : ''
