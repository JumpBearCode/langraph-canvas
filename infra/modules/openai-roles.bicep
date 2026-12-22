// Cognitive Services OpenAI User on an existing Azure OpenAI / Foundry account,
// for the identities that call the model (the web app's Test Run, the runtime).
param accountName string
param principalIds array

// Role definition id read from Azure with `az role definition list` on 2026-12-21.
var openAiUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'

resource account 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = {
  name: accountName
}
resource assignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in principalIds: {
    scope: account
    name: guid(account.id, principalId, openAiUser)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', openAiUser)
      principalId: principalId
      principalType: 'ServicePrincipal'
    }
  }
]
