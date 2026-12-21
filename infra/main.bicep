// langraph-canvas infrastructure. Resource-group scope; create the group first.
//
// NOT YET PROVISIONED ANYWHERE. Compiled locally only.
//
// Role assignments are off by default: in the previous project the deploying
// account had no Microsoft.Authorization/roleAssignments/write, and declaring
// them made every provision fail. Hand the list in README.md to the cloud team,
// or set deployRoleAssignments=true if your account is allowed to assign roles.
extension microsoftGraphV1

param location string = resourceGroup().location
@description('Short lowercase prefix for every resource name, e.g. kmxlgcsbx')
@minLength(3)
@maxLength(14)
param prefix string
param tenantId string = tenant().tenantId
@description('Tag of the platform image in ACR (repository lgc). Build and push it before provisioning the compute.')
param platformImageTag string
@description('Azure OpenAI / Foundry endpoint, e.g. https://<name>.openai.azure.com')
param openAiEndpoint string
param models string = 'gpt-4o-mini,gpt-4o'
@description('Object id of the Entra group whose members may read every DAG.')
param readerGroupObjectId string
@description('Extra hostnames (custom domains) that users sign in through. Every one needs its callback declared here, or a provision wipes it.')
param extraHostnames array = []
param deployRoleAssignments bool = false
@description('Cron in UTC. 13:00 UTC = 08:00 US Eastern in winter, 09:00 in summer.')
param batchCron string = '0 13 * * *'
param langsmithProject string = 'langraph-canvas'
param tags object = {}

var webAppName = '${prefix}-web'
var appRegistrationName = '${prefix}-auth'
var apiUri = 'api://${tenantId}/${appRegistrationName}'
var acrServer = '${acr.name}.azurecr.io'
var filesystem = 'lgc'
var hostnames = concat(['${webAppName}.azurewebsites.net'], extraHostnames)

// Role definition ids, read from Azure with `az role definition list` on 2026-12-21.
var roles = {
  blobDataOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  blobDataReader: '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrTasksContributor: 'fb382eab-e894-4461-af04-94435c366c3f'
  containerAppsContributor: '358470bc-b998-42bd-ab17-a7e34c199c0f'
  containerAppsJobsContributor: '4e3d2b60-56ae-4dc6-a233-09c8e5a82e68'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
}

// ---------------------------------------------------------------- identities
// User-assigned on purpose: they outlive a rebuild of the app they are attached to.
resource easyAuthIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-easyauth-uai' // FIC only. Attach to nothing but the web app.
  location: location
  tags: tags
}
resource webIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-web-uai'
  location: location
  tags: tags
}
resource jobIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-job-uai'
  location: location
  tags: tags
}

// ---------------------------------------------------------------- logs
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs'
  location: location
  tags: tags
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: 30 }
}

// ---------------------------------------------------------------- storage (ADLS Gen2)
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: replace('${prefix}st', '-', '')
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    isHnsEnabled: true // directory ownership is what enforces "only the author writes"
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
  }
}
resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}
resource container 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: filesystem
}

// ---------------------------------------------------------------- registry
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: replace('${prefix}acr', '-', '')
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

// ---------------------------------------------------------------- cosmos
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: '${prefix}-cosmos'
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    capabilities: [{ name: 'EnableServerless' }]
    locations: [{ locationName: location, failoverPriority: 0 }]
    disableLocalAuth: true
  }
}
resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: cosmos
  name: 'lgc'
  properties: { resource: { id: 'lgc' } }
}
// Partition keys: transcripts is a placeholder until the real sample data arrives.
var cosmosContainers = [
  { name: 'transcripts', key: '/id' }
  { name: 'insights', key: '/dag' }
  { name: 'state', key: '/id' }
]
resource cosmosContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = [
  for c in cosmosContainers: {
    parent: cosmosDb
    name: c.name
    properties: { resource: { id: c.name, partitionKey: { paths: [c.key], kind: 'Hash' } } }
  }
]
// Cosmos data-plane roles are Cosmos's own resource type, not Microsoft.Authorization,
// so a Contributor on the account can create them. 0001 = data reader, 0002 = data contributor.
resource cosmosWebReader 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, webIdentity.id, 'reader')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000001'
    principalId: webIdentity.properties.principalId
    scope: cosmos.id
  }
}
resource cosmosJobContributor 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, jobIdentity.id, 'contributor')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: jobIdentity.properties.principalId
    scope: cosmos.id
  }
}

// ---------------------------------------------------------------- key vault
// Holds one secret, added by hand after provisioning:  langsmith-api-key
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: '${prefix}-kv'
  location: location
  tags: tags
  properties: {
    tenantId: tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
  }
}
var langsmithSecretUri = '${vault.properties.vaultUri}secrets/langsmith-api-key'

// ---------------------------------------------------------------- app registration
resource appRegistration 'Microsoft.Graph/applications@v1.0' = {
  displayName: appRegistrationName
  uniqueName: appRegistrationName
  signInAudience: 'AzureADMyOrg'
  // No groupMembershipClaims: the app never looks at groups.
  identifierUris: [apiUri]
  api: {
    requestedAccessTokenVersion: 2
    oauth2PermissionScopes: [
      {
        id: guid(appRegistrationName, 'user_impersonation')
        value: 'user_impersonation'
        type: 'User'
        isEnabled: true
        adminConsentDisplayName: 'Access langraph-canvas as the user'
        adminConsentDescription: 'Lets the web app call its own API as the signed-in user; the token is the input to On-Behalf-Of.'
        userConsentDisplayName: 'Access langraph-canvas as you'
        userConsentDescription: 'Lets the app act as you.'
      }
    ]
  }
  web: {
    redirectUris: [for host in hostnames: 'https://${host}/.auth/login/aad/callback']
    implicitGrantSettings: { enableIdTokenIssuance: true }
  }
  requiredResourceAccess: [
    {
      resourceAppId: '00000003-0000-0000-c000-000000000000' // Microsoft Graph
      resourceAccess: [{ id: 'e1fe6dd8-ba31-4d61-89e7-88639da4683d', type: 'Scope' }] // User.Read
    }
    {
      // Azure Storage user_impersonation: what OBO asks for. Needs ADMIN CONSENT,
      // because an OBO exchange cannot show a consent prompt.
      // Ids read with `az ad sp show --id e406a681-...` on 2026-12-21.
      resourceAppId: 'e406a681-f3d4-42a8-90b6-c2b029497af1'
      resourceAccess: [{ id: '03e0da56-190b-40ad-a80c-ea378c433f7f', type: 'Scope' }]
    }
  ]
}
resource easyAuthFic 'Microsoft.Graph/applications/federatedIdentityCredentials@v1.0' = {
  name: '${appRegistration.uniqueName}/easyauth-fic'
  audiences: ['api://AzureADTokenExchange']
  issuer: '${az.environment().authentication.loginEndpoint}${tenantId}/v2.0'
  subject: easyAuthIdentity.properties.principalId
  description: 'EasyAuth and the OBO exchange authenticate as the app with this identity instead of a secret'
}
resource servicePrincipal 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: appRegistration.appId
  // Entra refuses sign-in to anyone not assigned to the enterprise app. Assign
  // the analyst group to it (cloud team / app owner); nothing in code checks it.
  appRoleAssignmentRequired: true
}

// ---------------------------------------------------------------- web app
resource plan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: '${prefix}-plan'
  location: location
  tags: tags
  kind: 'linux'
  sku: { name: 'B1', tier: 'Basic' }
  properties: { reserved: true }
}
resource web 'Microsoft.Web/sites@2023-12-01' = {
  name: webAppName
  location: location
  tags: tags
  kind: 'app,linux,container'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${easyAuthIdentity.id}': {}, '${webIdentity.id}': {} }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    keyVaultReferenceIdentity: webIdentity.id
    siteConfig: {
      alwaysOn: true
      linuxFxVersion: 'DOCKER|${acrServer}/lgc:${platformImageTag}'
      acrUseManagedIdentityCreds: true
      acrUserManagedIdentityID: webIdentity.properties.clientId
      ftpsState: 'Disabled'
      minTlsVersion: '1.2'
      httpLoggingEnabled: true
      appSettings: [
        { name: 'WEBSITES_PORT', value: '8000' }
        { name: 'LGC_MODE', value: 'azure' }
        { name: 'LGC_MODELS', value: models }
        { name: 'AZURE_TENANT_ID', value: tenantId }
        { name: 'AZURE_CLIENT_ID', value: webIdentity.properties.clientId }
        { name: 'LGC_APP_CLIENT_ID', value: appRegistration.appId }
        { name: 'OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID', value: easyAuthIdentity.properties.clientId }
        { name: 'AZURE_OPENAI_ENDPOINT', value: openAiEndpoint }
        { name: 'LGC_STORAGE_ACCOUNT', value: storage.name }
        { name: 'LGC_STORAGE_FILESYSTEM', value: filesystem }
        { name: 'LGC_COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
        { name: 'LGC_SUBSCRIPTION_ID', value: subscription().subscriptionId }
        { name: 'LGC_RESOURCE_GROUP', value: resourceGroup().name }
        { name: 'LGC_ACR_NAME', value: acr.name }
        { name: 'LGC_PLATFORM_IMAGE', value: 'lgc:${platformImageTag}' }
        { name: 'LGC_JOB_NAME', value: '${prefix}-batch' }
        { name: 'LGC_API_APP_NAME', value: '${prefix}-api' }
        { name: 'LANGSMITH_TRACING', value: 'true' }
        { name: 'LANGSMITH_PROJECT', value: '${langsmithProject}-test' }
        { name: 'LANGSMITH_API_KEY', value: '@Microsoft.KeyVault(SecretUri=${langsmithSecretUri})' }
      ]
    }
  }
}
resource webDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: web
  properties: {
    workspaceId: logs.id
    logs: [
      { category: 'AppServiceConsoleLogs', enabled: true }
      { category: 'AppServiceHTTPLogs', enabled: true }
      { category: 'AppServicePlatformLogs', enabled: true }
    ]
  }
}
resource authSettings 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: web
  name: 'authsettingsV2'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          openIdIssuer: '${az.environment().authentication.loginEndpoint}${tenantId}/v2.0'
          clientId: appRegistration.appId
          clientSecretSettingName: 'OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID'
        }
        validation: { allowedAudiences: [apiUri, appRegistration.appId] }
        login: {
          // The scope requested here must match what the app registration
          // declares above. Last time a scope was declared and consented but
          // never requested at login, so the token lacked it. The token store
          // then holds an access token whose audience is this app: the OBO input.
          loginParameters: [
            'scope=openid profile email offline_access ${apiUri}/user_impersonation'
            'response_type=code id_token'
          ]
        }
      }
    }
    login: { tokenStore: { enabled: true } }
  }
}

// ---------------------------------------------------------------- container apps
resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-cae'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: { customerId: logs.properties.customerId, sharedKey: logs.listKeys().primarySharedKey }
    }
  }
}
var runtimeEnv = [
  { name: 'LGC_MODE', value: 'azure' }
  { name: 'AZURE_TENANT_ID', value: tenantId }
  { name: 'AZURE_CLIENT_ID', value: jobIdentity.properties.clientId }
  { name: 'AZURE_OPENAI_ENDPOINT', value: openAiEndpoint }
  { name: 'LGC_COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
  { name: 'LANGSMITH_TRACING', value: 'true' }
  { name: 'LANGSMITH_PROJECT', value: langsmithProject }
  { name: 'LANGSMITH_API_KEY', secretRef: 'langsmith-api-key' }
]
var runtimeSecrets = [{ name: 'langsmith-api-key', keyVaultUrl: langsmithSecretUri, identity: jobIdentity.id }]
var runtimeRegistries = [{ server: acrServer, identity: jobIdentity.id }]
// Both start on the platform image (zero graphs). The first Deploy from the
// canvas repoints them at lgc-graphs:<tag>.
resource batchJob 'Microsoft.App/jobs@2024-03-01' = {
  name: '${prefix}-batch'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${jobIdentity.id}': {} } }
  properties: {
    environmentId: environment.id
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: batchCron, parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 21600 // 6 hours: must exceed the window the batch is throttled to
      replicaRetryLimit: 1
      secrets: runtimeSecrets
      registries: runtimeRegistries
    }
    template: {
      containers: [
        {
          name: 'runner'
          image: '${acrServer}/lgc:${platformImageTag}'
          command: ['python', '-m', 'lgc.runner']
          env: runtimeEnv
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
    }
  }
}
resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-api'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${jobIdentity.id}': {} } }
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: false, targetPort: 8000 } // POC: reachable only inside the environment
      secrets: runtimeSecrets
      registries: runtimeRegistries
    }
    template: {
      containers: [
        {
          name: 'api'
          image: '${acrServer}/lgc:${platformImageTag}'
          command: ['uvicorn', 'lgc.serve:app', '--host', '0.0.0.0', '--port', '8000']
          env: runtimeEnv
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 2 }
    }
  }
}

// ---------------------------------------------------------------- role assignments (off by default)
// Not here, because the resource lives elsewhere: Cognitive Services OpenAI User
// (5e0bd9bd-7b93-4f28-af87-19fc36ad61bd) on the Foundry resource for webIdentity and jobIdentity.
resource readersBlobReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: container
  name: guid(container.id, 'readers-blob-reader')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataReader)
    principalId: readerGroupObjectId
    principalType: 'Group'
  }
}
resource webBlobOwner 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: container
  name: guid(container.id, 'web-blob-owner')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataOwner)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource webAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: acr
  name: guid(acr.id, 'web-pull')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource webAcrTasks 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: acr
  name: guid(acr.id, 'web-tasks')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrTasksContributor)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource jobAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: acr
  name: guid(acr.id, 'job-pull')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    principalId: jobIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource webVaultSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: vault
  name: guid(vault.id, 'web-secrets')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource jobVaultSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: vault
  name: guid(vault.id, 'job-secrets')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
    principalId: jobIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource jobUpdateRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: batchJob
  name: guid(batchJob.id, 'web-update')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.containerAppsJobsContributor)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource apiUpdateRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: apiApp
  name: guid(apiApp.id, 'web-update')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.containerAppsContributor)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

output webUrl string = 'https://${web.properties.defaultHostName}'
output acrLoginServer string = acrServer
output appClientId string = appRegistration.appId
output webIdentityPrincipalId string = webIdentity.properties.principalId
output jobIdentityPrincipalId string = jobIdentity.properties.principalId
output storageContainerId string = container.id
