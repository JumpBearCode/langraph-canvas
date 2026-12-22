// langraph-canvas infrastructure. Resource-group scope; create the group first.
//
// Provision in two passes, because the compute needs images that need the registry:
//   1. imageTag=''      -> everything except the web app and the container apps
//   2. build and push lgc-web:<tag> and lgc-runtime:<tag>, then imageTag='<tag>'
//
// `tier` picks the sizes:  basic = cheapest that works (POC),  standard = what
// to ask for in a company subscription. Only basic has ever been deployed.
extension microsoftGraphV1

param location string = resourceGroup().location
@description('Region for the App Service plan and web app only. A subscription can have zero App Service quota in one region and some in another.')
param appServiceLocation string = location
@description('Region for Postgres only. Some subscriptions cannot create the small Burstable sizes in every region.')
param postgresLocation string = location
@description('Override when a failed attempt left the default name unusable: Azure keeps a deleted server name tied to its old region for a while.')
param postgresServerName string = '${prefix}-pg'
@description('Short lowercase prefix for every resource name, e.g. lgcdev')
@minLength(3)
@maxLength(12)
param prefix string
@allowed(['basic', 'standard'])
param tier string = 'basic'
param tenantId string = tenant().tenantId
@description('Tag of lgc-web and lgc-runtime in the registry. Empty = do not create the compute yet.')
param imageTag string = ''

@description('Existing Azure OpenAI / Foundry resource the graphs call.')
param openAiEndpoint string
param openAiResourceGroup string
param openAiAccountName string
@description('Comma-separated deployment names offered in the canvas.')
param models string = 'gpt-4.1-mini'

@description('Object id of the Entra group whose members may read every DAG.')
param readerGroupObjectId string
@description('Object ids (groups or users) allowed to sign in to the app.')
param appUserObjectIds array
@description('Entra principal that administers Postgres (creates the roles for the managed identities).')
param pgAdminObjectId string
param pgAdminName string
@allowed(['User', 'Group', 'ServicePrincipal'])
param pgAdminType string = 'User'
@description('Optional: a principal that may write Cosmos data, to load sample transcripts.')
param cosmosSeederObjectId string = ''

@description('Extra hostnames (custom domains) that users sign in through. Every one needs its callback declared here, or a provision wipes it.')
param extraHostnames array = []
@description('False when the deploying account lacks Microsoft.Authorization/roleAssignments/write; then hand the list in doc/design.html to the cloud team.')
param deployRoleAssignments bool = true
@description('False when the deploying account cannot grant tenant-wide admin consent; then ask an Entra admin for it.')
param grantAdminConsent bool = true
@description('True once the secret langsmith-api-key exists in the key vault. Until then runs are explicitly untraced.')
param langsmithEnabled bool = false
param langsmithProject string = 'langraph-canvas'
@description('How often the batch job wakes to look for due schedules and queued runs (UTC cron).')
param batchWakeCron string = '*/5 * * * *'
param tags object = {}

var sizes = {
  basic: {
    plan: { name: 'B1', tier: 'Basic', capacity: 1 }
    postgres: { name: 'Standard_B1ms', tier: 'Burstable', storageGb: 32, highAvailability: 'Disabled', backupDays: 7 }
    storageSku: 'Standard_LRS'
    registrySku: 'Basic'
    apiMinReplicas: 0 // scales to zero; the first call after idle waits for a cold start
    logRetentionDays: 30
  }
  standard: {
    plan: { name: 'P0v3', tier: 'Premium0V3', capacity: 2 }
    postgres: { name: 'Standard_D2ds_v5', tier: 'GeneralPurpose', storageGb: 64, highAvailability: 'ZoneRedundant', backupDays: 14 }
    storageSku: 'Standard_ZRS'
    registrySku: 'Standard'
    apiMinReplicas: 1
    logRetentionDays: 90
  }
}
var size = sizes[tier]
var deployCompute = !empty(imageTag)

var webAppName = '${prefix}-web'
var appRegistrationName = '${prefix}-auth'
var apiUri = 'api://${tenantId}/${appRegistrationName}'
var issuer = '${az.environment().authentication.loginEndpoint}${tenantId}/v2.0'
var acrServer = '${acr.name}.azurecr.io'
var filesystem = 'lgc'
var hostnames = concat(['${webAppName}.azurewebsites.net'], extraHostnames)

// Role definition ids, read from Azure with `az role definition list` on 2026-12-21.
var roles = {
  blobDataOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  blobDataReader: '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  containerAppsJobsOperator: 'b9a307c4-5aa3-4b52-ba60-2b17c136cd7b'
}

// ---------------------------------------------------------------- identities
// User-assigned on purpose: they outlive a rebuild of the app they are attached to.
resource easyAuthIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-easyauth-uai' // proves the app registration's identity (FIC). Attach to nothing but the web app.
  location: location
  tags: tags
}
resource webIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-web-uai' // what the App Service runs as
  location: location
  tags: tags
}
resource runtimeIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-runtime-uai' // what the container side (API + batch job) runs as
  location: location
  tags: tags
}

// ---------------------------------------------------------------- logs
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs'
  location: location
  tags: tags
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: size.logRetentionDays }
}
resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${prefix}-appinsights'
  location: location
  tags: tags
  kind: 'web'
  properties: { Application_Type: 'web', WorkspaceResourceId: logs.id }
}

// ---------------------------------------------------------------- storage (ADLS Gen2)
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: replace('${prefix}st', '-', '')
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: size.storageSku }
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
  sku: { name: size.registrySku }
  properties: { adminUserEnabled: false }
}

// ---------------------------------------------------------------- postgres (registry, schedules, run history)
// Entra-only: no password exists. infra/pg_init.py then creates one role per managed identity.
resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: postgresServerName
  location: postgresLocation
  tags: tags
  sku: { name: size.postgres.name, tier: size.postgres.tier }
  properties: {
    version: '16'
    storage: { storageSizeGB: size.postgres.storageGb }
    authConfig: { activeDirectoryAuth: 'Enabled', passwordAuth: 'Disabled', tenantId: tenantId }
    highAvailability: { mode: size.postgres.highAvailability }
    backup: { backupRetentionDays: size.postgres.backupDays, geoRedundantBackup: 'Disabled' }
    network: { publicNetworkAccess: 'Enabled' }
  }
}
// The three children are chained: the server refuses concurrent changes ("ServerIsBusy").
resource postgresDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: 'lgc'
}
resource postgresAdmin 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: postgres
  name: pgAdminObjectId
  dependsOn: [postgresDatabase]
  properties: { principalType: pgAdminType, principalName: pgAdminName, tenantId: tenantId }
}
// Public endpoint, reachable from Azure-hosted callers only; every connection still needs an Entra token.
// The standard tier's next step is a private endpoint (not in this template).
resource postgresAllowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgres
  name: 'AllowAllAzureServicesAndResourcesWithinAzureIps'
  dependsOn: [postgresAdmin]
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

// ---------------------------------------------------------------- cosmos (stand-in for the real transcript store)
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
// transcripts: /id is a placeholder until the real sample data arrives.
// insights: partitioned by the transcript they belong to, so "everything known about this call" is one partition.
var cosmosContainers = [
  { name: 'transcripts', key: '/id' }
  { name: 'insights', key: '/transcript_id' }
]
resource cosmosContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = [
  for c in cosmosContainers: {
    parent: cosmosDb
    name: c.name
    properties: { resource: { id: c.name, partitionKey: { paths: [c.key], kind: 'Hash' } } }
  }
]
// Cosmos data-plane roles are Cosmos's own resource type, not Microsoft.Authorization.
// 0001 = Built-in Data Reader, 0002 = Built-in Data Contributor.
resource cosmosWebReader 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, webIdentity.id, 'reader')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000001'
    principalId: webIdentity.properties.principalId
    scope: cosmos.id
  }
}
resource cosmosRuntimeContributor 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, runtimeIdentity.id, 'contributor')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: runtimeIdentity.properties.principalId
    scope: cosmos.id
  }
}
resource cosmosSeeder 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = if (!empty(cosmosSeederObjectId)) {
  parent: cosmos
  name: guid(cosmos.id, cosmosSeederObjectId, 'seeder')
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    principalId: cosmosSeederObjectId
    scope: cosmos.id
  }
}

// ---------------------------------------------------------------- key vault
// Holds one secret, added by hand:  langsmith-api-key   (then set langsmithEnabled=true)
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
        adminConsentDescription: 'Lets the web app call its own API as the signed-in user; the token is the input to On-Behalf-Of and what the runtime API accepts.'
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
  issuer: issuer
  subject: easyAuthIdentity.properties.principalId
  description: 'EasyAuth and the OBO exchange authenticate as the app with this identity instead of a secret'
}
resource servicePrincipal 'Microsoft.Graph/servicePrincipals@v1.0' = {
  appId: appRegistration.appId
  // Entra refuses sign-in to anyone not assigned to the enterprise app. Nothing in code checks it.
  appRoleAssignmentRequired: true
}
// Who may sign in. 0000... is the default "access the application" role of an app with no custom roles.
resource appUsers 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for principalId in appUserObjectIds: {
    appRoleId: '00000000-0000-0000-0000-000000000000'
    principalId: principalId
    resourceId: servicePrincipal.id
  }
]
// Tenant-wide admin consent, so no user ever sees a consent prompt (OBO cannot show one).
resource storageApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: 'e406a681-f3d4-42a8-90b6-c2b029497af1'
}
resource graphApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: '00000003-0000-0000-c000-000000000000'
}
resource consentStorage 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (grantAdminConsent) {
  clientId: servicePrincipal.id
  consentType: 'AllPrincipals'
  resourceId: storageApi.id
  scope: 'user_impersonation'
}
resource consentSignIn 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = if (grantAdminConsent) {
  clientId: servicePrincipal.id
  consentType: 'AllPrincipals'
  resourceId: graphApi.id
  scope: 'openid profile email offline_access User.Read'
}

// ---------------------------------------------------------------- settings shared by the web app and the container side
var tracingSettings = langsmithEnabled
  ? [
      { name: 'LANGSMITH_TRACING', value: 'true' }
      { name: 'LANGSMITH_PROJECT', value: langsmithProject }
    ]
  : [{ name: 'LGC_ALLOW_NO_TRACING', value: '1' }]
var commonSettings = concat(
  [
    { name: 'LGC_MODE', value: 'azure' }
    { name: 'LGC_MODELS', value: models }
    { name: 'AZURE_TENANT_ID', value: tenantId }
    { name: 'AZURE_OPENAI_ENDPOINT', value: openAiEndpoint }
    { name: 'LGC_STORAGE_ACCOUNT', value: storage.name }
    { name: 'LGC_STORAGE_FILESYSTEM', value: filesystem }
    { name: 'LGC_COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
    { name: 'LGC_PG_HOST', value: postgres.properties.fullyQualifiedDomainName }
    { name: 'LGC_PG_DATABASE', value: postgresDatabase.name }
    { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
  ],
  tracingSettings
)

// ---------------------------------------------------------------- container apps (the runtime)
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
var runtimeEnv = concat(
  commonSettings,
  [
    { name: 'AZURE_CLIENT_ID', value: runtimeIdentity.properties.clientId }
    { name: 'LGC_PG_USER', value: runtimeIdentity.name }
  ],
  langsmithEnabled ? [{ name: 'LANGSMITH_API_KEY', secretRef: 'langsmith-api-key' }] : []
)
var runtimeSecrets = langsmithEnabled
  ? [{ name: 'langsmith-api-key', keyVaultUrl: langsmithSecretUri, identity: runtimeIdentity.id }]
  : []
var runtimeRegistries = [{ server: acrServer, identity: runtimeIdentity.id }]
var runtimeImage = '${acrServer}/lgc-runtime:${imageTag}'

resource batchJob 'Microsoft.App/jobs@2024-03-01' = if (deployCompute) {
  name: '${prefix}-batch'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${runtimeIdentity.id}': {} } }
  properties: {
    environmentId: environment.id
    configuration: {
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: batchWakeCron, parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: 21600 // 6 hours: must exceed the longest batch
      replicaRetryLimit: 0 // a retry would find nothing to claim; the next wake-up handles leftovers
      secrets: runtimeSecrets
      registries: runtimeRegistries
    }
    template: {
      containers: [
        {
          name: 'batch'
          image: runtimeImage
          command: ['python', '-m', 'container.batch']
          env: runtimeEnv
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
    }
  }
}
resource apiApp 'Microsoft.App/containerApps@2024-03-01' = if (deployCompute) {
  name: '${prefix}-api'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${runtimeIdentity.id}': {} } }
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000 }
      secrets: runtimeSecrets
      registries: runtimeRegistries
    }
    template: {
      containers: [
        {
          name: 'api'
          image: runtimeImage
          env: runtimeEnv
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      scale: { minReplicas: size.apiMinReplicas, maxReplicas: 3 }
    }
  }
}
// Callers must present a token issued for the app registration: the same token
// the web app's EasyAuth holds for a signed-in user. No token, no entry.
resource apiAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = if (deployCompute) {
  parent: apiApp
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: { unauthenticatedClientAction: 'Return401' }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: { clientId: appRegistration.appId, openIdIssuer: issuer }
        validation: { allowedAudiences: [apiUri, appRegistration.appId] }
      }
    }
  }
}

// ---------------------------------------------------------------- web app (canvas + control plane)
resource plan 'Microsoft.Web/serverfarms@2023-12-01' = if (deployCompute) {
  name: '${prefix}-plan'
  location: appServiceLocation
  tags: tags
  kind: 'linux'
  sku: { name: size.plan.name, tier: size.plan.tier, capacity: size.plan.capacity }
  properties: { reserved: true }
}
resource web 'Microsoft.Web/sites@2023-12-01' = if (deployCompute) {
  name: webAppName
  location: appServiceLocation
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
      linuxFxVersion: 'DOCKER|${acrServer}/lgc-web:${imageTag}'
      acrUseManagedIdentityCreds: true
      acrUserManagedIdentityID: webIdentity.properties.clientId
      ftpsState: 'Disabled'
      minTlsVersion: '1.2'
      httpLoggingEnabled: true
      appSettings: concat(
        commonSettings,
        [
          { name: 'WEBSITES_PORT', value: '8000' }
          { name: 'AZURE_CLIENT_ID', value: webIdentity.properties.clientId }
          { name: 'LGC_PG_USER', value: webIdentity.name }
          { name: 'LGC_APP_CLIENT_ID', value: appRegistration.appId }
          { name: 'OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID', value: easyAuthIdentity.properties.clientId }
          { name: 'LGC_RUNTIME_API_URL', value: 'https://${apiApp!.properties.configuration.ingress.fqdn}' }
          { name: 'LGC_BATCH_JOB_RESOURCE_ID', value: batchJob.id }
        ],
        langsmithEnabled
          ? [{ name: 'LANGSMITH_API_KEY', value: '@Microsoft.KeyVault(SecretUri=${langsmithSecretUri})' }]
          : []
      )
    }
  }
}
resource webDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (deployCompute) {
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
resource authSettings 'Microsoft.Web/sites/config@2023-12-01' = if (deployCompute) {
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
          openIdIssuer: issuer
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

// ---------------------------------------------------------------- role assignments
// The complete list of Azure RBAC this system needs. Nothing is assigned at runtime.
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
resource runtimeBlobReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: container
  name: guid(container.id, 'runtime-blob-reader')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataReader)
    principalId: runtimeIdentity.properties.principalId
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
resource runtimeAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: acr
  name: guid(acr.id, 'runtime-pull')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
    principalId: runtimeIdentity.properties.principalId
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
resource runtimeVaultSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments) {
  scope: vault
  name: guid(vault.id, 'runtime-secrets')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
    principalId: runtimeIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
// "Run now" starts the batch job instead of waiting for its timer. Start/stop only; it cannot change the job.
resource webStartsBatchJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployRoleAssignments && deployCompute) {
  scope: batchJob
  name: guid(resourceGroup().id, '${prefix}-batch', 'web-start')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.containerAppsJobsOperator)
    principalId: webIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
// The OpenAI resource lives in another resource group.
module openAiRoles 'modules/openai-roles.bicep' = if (deployRoleAssignments) {
  name: '${prefix}-openai-roles'
  scope: resourceGroup(openAiResourceGroup)
  params: {
    accountName: openAiAccountName
    principalIds: [webIdentity.properties.principalId, runtimeIdentity.properties.principalId]
  }
}

output acrName string = acr.name
output acrLoginServer string = acrServer
output appClientId string = appRegistration.appId
output postgresHost string = postgres.properties.fullyQualifiedDomainName
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output storageAccount string = storage.name
output webIdentity object = { name: webIdentity.name, principalId: webIdentity.properties.principalId }
output runtimeIdentity object = { name: runtimeIdentity.name, principalId: runtimeIdentity.properties.principalId }
output webUrl string = deployCompute ? 'https://${web!.properties.defaultHostName}' : ''
output apiUrl string = deployCompute ? 'https://${apiApp!.properties.configuration.ingress.fqdn}' : ''
