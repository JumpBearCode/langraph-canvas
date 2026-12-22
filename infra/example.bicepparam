// Copy to <name>.local.bicepparam (ignored by git) and fill in.
using 'main.bicep'

param prefix = 'lgcdev'               // 3-12 lowercase chars; storage, registry and web app names must be globally unique
param tier = 'basic'                  // 'basic' or 'standard'
param imageTag = readEnvironmentVariable('LGC_IMAGE_TAG', '')   // empty on the first pass

// The Azure OpenAI / Foundry resource the graphs call (it already exists).
param openAiEndpoint = 'https://<account>.openai.azure.com'
param openAiResourceGroup = '<its resource group>'
param openAiAccountName = '<account>'
param models = 'gpt-4.1-mini'         // comma-separated deployment names

param readerGroupObjectId = '<Entra group that may read every DAG>'
param appUserObjectIds = ['<group or user allowed to sign in>']
param pgAdminObjectId = '<Entra principal that administers Postgres>'
param pgAdminName = '<its sign-in name>'
param pgAdminType = 'User'            // 'User' | 'Group' | 'ServicePrincipal'
// param cosmosSeederObjectId = '<who may load sample transcripts>'
// param postgresLocation = 'centralus'       // only if the main region refuses the Postgres size
// param appServiceLocation = 'westus3'      // only if the main region has no App Service quota
// param deployRoleAssignments = false        // if you cannot assign roles: hand the list in doc/design.html to the cloud team
// param grantAdminConsent = false            // if you cannot grant tenant-wide consent
// param langsmithEnabled = true              // once the secret langsmith-api-key is in the key vault
