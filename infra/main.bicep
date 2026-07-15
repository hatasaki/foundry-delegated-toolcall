targetScope = 'subscription'

@minLength(1)
@maxLength(64)
@description('Azure Developer CLI environment name.')
param environmentName string

@description('Azure region for the resource group and Function App.')
param location string = 'japaneast'

@description('Optional resource group name. A deterministic name is used when omitted.')
param resourceGroupName string = ''

@description('Optional globally unique Function App name. A deterministic name is used when omitted.')
param functionAppName string = ''

@description('Use managed identity for Function deployment and host storage. This requires permission to create role assignments.')
param useManagedIdentityForStorage bool = true

var resourceToken = toLower(uniqueString(subscription().id, environmentName, location))
var resolvedResourceGroupName = !empty(resourceGroupName) ? resourceGroupName : 'rg-${environmentName}'
var resolvedFunctionAppName = !empty(functionAppName) ? functionAppName : 'func-mcp-${resourceToken}'
var tags = {
  'azd-env-name': environmentName
  workload: 'foundry-mcp-passthrough'
}

resource resourceGroup 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resolvedResourceGroupName
  location: location
  tags: tags
}

module functionModule './modules/function.bicep' = {
  scope: resourceGroup
  params: {
    name: resolvedFunctionAppName
    location: location
    resourceToken: resourceToken
    tags: tags
    useManagedIdentityForStorage: useManagedIdentityForStorage
  }
}

module storageRbac './modules/rbac.bicep' = if (useManagedIdentityForStorage) {
  scope: resourceGroup
  params: {
    storageAccountName: functionModule.outputs.storageAccountName
    principalId: functionModule.outputs.functionPrincipalId
  }
}

output AZURE_LOCATION string = location
output AZURE_RESOURCE_GROUP string = resourceGroup.name
output AZURE_FUNCTION_NAME string = functionModule.outputs.functionAppName
output SERVICE_MCP_NAME string = functionModule.outputs.functionAppName
output SERVICE_MCP_RESOURCE_GROUP string = resourceGroup.name
output MCP_FUNCTION_URL string = 'https://${functionModule.outputs.defaultHostname}/runtime/webhooks/mcp'
output APPLICATIONINSIGHTS_CONNECTION_STRING string = functionModule.outputs.applicationInsightsConnectionString
output FUNCTION_STORAGE_AUTH_MODE string = useManagedIdentityForStorage ? 'managedIdentity' : 'connectionString'
