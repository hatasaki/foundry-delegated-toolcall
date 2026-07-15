# Foundry Hosted Agent × Azure Functions MCP
## Custom OAuth Identity Passthrough / User Delegated 実装仕様書

> **状態:** 2026-07-15 実装・Azure デプロイ・実環境 E2E 検証済み
> **対象:** 本リポジトリの `azd up` アセット
> **既存 Foundry project:** `FOUNDRY_PROJECT_ENDPOINT` で指定

本書は、Microsoft Foundry Hosted Agent から Foundry Toolbox を経由し、Azure Functions 上の MCP サーバーを、利用者ごとの **Custom OAuth Identity Passthrough** で呼び出す構成の確定仕様である。設計案ではなく、現在のリポジトリ実装と 2026-07-15 の実環境検証結果を記録する。

以前検討した `UserEntraToken` 方式は、この実装の認証方式ではない。検証時に Foundry broker の `Audience for incoming token is incorrect` が発生したため、本実装は分離された Entra 2-App 構成と `authType=OAuth2` を使用する。

---

## 0. 確定事項

| 項目 | 確定値 |
|---|---|
| MCP 認証方式 | **Custom OAuth Identity Passthrough** |
| Foundry connection | `RemoteTool` / `authType=OAuth2`、既定名 `mcpconn` |
| Entra 構成 | MCP API App と OAuth client App を分離した **2-App 構成** |
| MCP サーバー | Azure Functions MCP extension / Python v2 `mcpToolTrigger` |
| MCP transport | **Streamable HTTP**、`/runtime/webhooks/mcp` |
| Function hosting | Azure Functions **Flex Consumption FC1**、Python 3.13 |
| Function 認証 | Easy Auth `Return401` で全 request を認証し、各 tool で `tid` / `scp` / `oid` を再検証 |
| 匿名アクセス | なし。`initialize`、`tools/list`、`tools/call` を含む全 MCP request が認証必須 |
| Hosted Agent | Microsoft Agent Framework、`FoundryToolbox`、`ResponsesHostServer` |
| Optional model client | 別 Foundry account の OpenAI v1 endpoint を使う `OpenAIChatClient` |
| Agent runtime | `python_3_13` / Responses protocol `2.0.0` |
| Agent deployment | deterministic source ZIP + Foundry REST multipart upload + `remote_build` |
| Foundry project | 既存 project と既存 model deployment を使用 |
| 自動化 | `azd up` hooks で Function、Entra Apps、consent、connection、Toolbox、Hosted Agent を構成 |
| デプロイ状態 | 非公開の検証環境へ `azd up` 成功、Function / Toolbox / Hosted Agent 反映済み |
| 既定リージョン | `japaneast`。`AZURE_LOCATION` で変更可能 |
| secret 方針 | client secret をソース、azd env、ログ、Hosted Agent env に保存しない |

> **Preview:** Functions MCP bindings、Toolbox、Hosted Agents、source-code deployment、および関連 API は Preview/Beta surface を含む。API version は `hooks/common.py` に集約し、更新時は再検証する。

---

## 1. アーキテクチャと認証フロー

```text
┌──────────────┐
│ End user /   │
│ azd ai invoke│
└──────┬───────┘
       │ 1. Foundry Agent endpoint を呼び出す
       ▼
┌───────────────────────────────┐
│ Microsoft Foundry Gateway     │
│ Hosted Agent /responses       │
│ Authorization を終端          │
└──────────────┬────────────────┘
               │ 2. agent identity + x-agent-foundry-call-id
               ▼
┌───────────────────────────────┐
│ Hosted Agent                  │
│ Agent Framework               │
│ FoundryChatClient             │
│ FoundryToolbox                │
│ ResponsesHostServer           │
└──────────────┬────────────────┘
               │ 3. Toolbox versioned MCP endpoint
               ▼
┌───────────────────────────────┐
│ Foundry Toolbox               │
│ connection: mcpconn           │
│ RemoteTool / OAuth2           │
└──────────────┬────────────────┘
               │
               │ 初回: oauth_consent_request / consent_link
               │ 同意後: per-user credential を取得・保存・更新
               │
               │ 4. Authorization: Bearer <delegated token>
               │    aud = api://<MCP API App ID>
               │    scp = access_as_user
               ▼
┌───────────────────────────────┐
│ Azure Functions MCP server    │
│ /runtime/webhooks/mcp         │
│ Easy Auth: 全 request を認証  │
│ Python MCP tool triggers      │
│ context: tid/scp/oid 再検証   │
└───────────────────────────────┘
```

### 1.1 初回利用

1. 利用者が Agent に MCP tool の実行を依頼する。
2. Foundry が connection `mcpconn` に利用者の OAuth credential がないことを検出する。
3. Agent 応答に `type=oauth_consent_request` と `consent_link` が返る。
4. 利用者は App B（OAuth client App）で対象テナントにサインインする。
5. App A の `access_as_user` scope に対する authorization code flow が完了する。
6. Foundry が利用者ごとの access token / refresh token を管理する。
7. 呼び出しを再送すると、Toolbox が App A audience の token を MCP Function へ付与する。

### 1.2 2回目以降

- OAuth credential の単位は **Foundry project × connection name × user**。
- access token 失効時は `offline_access` と refresh URL により Foundry が更新する。
- Hosted Agent コンテナは利用者の生 bearer token を受け取らない。
- Function アプリケーションコードは `Authorization` header を認証根拠として読まず、Easy Auth が生成した検証済み `X-MS-CLIENT-PRINCIPAL` のみを使用する。
- Function 側で OBO token exchange は行わない。

---

## 2. リポジトリ構成

```text
foundry_delegated_toolcall/
├─ azure.yaml
├─ .env.example
├─ README.md
├─ foundry-hosted-agent-mcp-passthrough-spec.md
├─ foundry-hosted-agent-mcp-userentratoken-spec.md   # 比較用の旧方式
├─ requirements-dev.txt
├─ pyproject.toml
│
├─ infra/
│  ├─ main.bicep
│  ├─ main.parameters.json
│  └─ modules/
│     ├─ function.bicep
│     └─ rbac.bicep
│
├─ hooks/
│  ├─ common.py                 # API versions、HTTP/CLI、secret guard
│  ├─ package_function.py       # Linux Python 3.13 dependencies bundle
│  ├─ package-function.sh
│  ├─ package-function.ps1
│  ├─ preprovision.py
│  ├─ preprovision.sh
│  ├─ preprovision.ps1
│  ├─ postprovision.py          # Entra Apps、grant、connection、Easy Auth
│  ├─ postprovision.sh
│  ├─ postprovision.ps1
│  ├─ postdeploy.py             # trigger readiness、Toolbox、Hosted Agent
│  ├─ deploy-agent.sh
│  └─ deploy-agent.ps1
│
├─ src/
│  ├─ mcp_server/
│  │  ├─ function_app.py
│  │  ├─ auth.py
│  │  ├─ tools.py
│  │  ├─ host.json
│  │  ├─ requirements.txt
│  │  ├─ local.settings.json.example
│  │  └─ .funcignore
│  ├─ hosted_agent/
│  │  ├─ main.py
│  │  ├─ requirements.txt
│  │  ├─ agent.yaml             # 参照用。deploy hook が REST metadata を生成
│  │  └─ .env.example
│  └─ hosted_agent_openai_v1/
│     ├─ main.py                # 別 account の OpenAI v1 endpoint を直接利用
│     ├─ requirements.txt
│     ├─ agent.yaml
│     └─ .env.example
│
├─ toolbox/
│  └─ toolbox.yaml              # connection attachment の参照テンプレート
│
├─ tests/
│  ├─ conftest.py
│  ├─ test_auth.py
│  ├─ test_common.py
│  ├─ test_function_app.py
│  ├─ test_openai_v1_agent.py
│  ├─ test_public_release.py
│  ├─ test_postprovision.py
│  └─ test_postdeploy.py
│
└─ .vscode/
   └─ mcp.json                  # ローカル専用 principal fixture
```

`.azure/<environment>/.env` は `azd env new` が生成する。secret はこのファイルに保存しない。

---

## 3. 前提条件と権限

### 3.1 ローカルツール

| ツール | 要件 |
|---|---|
| Azure Developer CLI | `azd >= 1.17.2` |
| Foundry azd extension | `microsoft.foundry >= 1.0.0-beta.1` |
| Python | Python 3.13。Function bundle も Linux Python 3.13 向けに生成 |
| Azure CLI | 診断、Bicep の明示検証、direct REST に推奨。実環境は `2.88.0` |
| Azure Functions Core Tools | ローカル `func start` を行う場合は `4.0.7030` 以上 |

`preprovision` は `azd ai connection create --help` と `azd ai toolbox create --help` を確認し、OAuth2 connection と connection-backed Toolbox に必要な CLI capability がなければ fail fast する。

### 3.2 Azure / Foundry / Entra 権限

| 対象 | 必要権限 |
|---|---|
| Azure resource group | `Contributor` |
| Storage RBAC assignment | `User Access Administrator` または `Owner` |
| Existing Foundry project | `Foundry Project Manager` |
| Optional target model account | hosting project と同一 Entra tenant。deploy 実行者は `Owner` または `User Access Administrator` |
| Microsoft Entra | App 作成、service principal、delegated grant、admin consent が可能な管理者 |
| End user | 同一 tenant の `Foundry Agent Consumer` 以上 |

OAuth identity passthrough は Foundry project と利用者が同一 Entra tenant である必要がある。cross-tenant token exchange は対象外。

---

## 4. パラメータと azd 環境変数

### 4.1 必須入力

公開リポジトリには実値を保存しない。[`.env.example`](.env.example) を Git 管理外の `.env` にコピーし、次の値を設定して `azd env set --file .env` で取り込む。

| 変数 | 例 | 用途 |
|---|---|---|
| `AZURE_SUBSCRIPTION_ID` | `<subscription-guid>` | Function resources の subscription |
| `AZURE_TENANT_ID` | `<tenant-guid>` | Entra Apps と OAuth authority の tenant |
| `FOUNDRY_PROJECT_ENDPOINT` | `https://<account>.services.ai.azure.com/api/projects/<project>` | 既存 Foundry project data-plane endpoint |
| `AZURE_AI_MODEL_DEPLOYMENT_NAME` | `<model-deployment-name>` | 既存 chat model deployment |

### 4.2 既定値

| 変数 | 既定値 |
|---|---|
| `AZURE_LOCATION` | `japaneast` |
| `MCP_API_APP_NAME` | `mcp-func-api` |
| `MCP_OAUTH_CLIENT_APP_NAME` | `foundry-mcp-oauth-client` |
| `MCP_SCOPE_NAME` | `access_as_user` |
| `MCP_CONNECTION_NAME` | `mcpconn` |
| `TOOLBOX_NAME` | `agent-tools` |
| `HOSTED_AGENT_NAME` | `mcp-passthrough-agent` |
| `DEPLOY_OPENAI_V1_HOSTED_AGENT` | `false` |
| `OPENAI_V1_HOSTED_AGENT_NAME` | `mcp-openai-v1-agent` |
| `HOSTED_AGENT_RUNTIME` | `python_3_13` |
| `HOSTED_AGENT_RESPONSES_PROTOCOL_VERSION` | `2.0.0` |
| `HOSTED_AGENT_CPU` | `1` |
| `HOSTED_AGENT_MEMORY` | `2Gi` |
| `HOSTED_AGENT_DEPLOY_TIMEOUT_SECONDS` | `900` |
| `FORCE_RECREATE_MCP_CONNECTION` | `false` |

### 4.3 任意入力

| 変数 | 用途 |
|---|---|
| `FOUNDRY_PROJECT_RESOURCE_ID` | endpoint から ARM ID を一意に解決できない場合に指定。通常は自動解決 |
| `MCP_API_APP_CLIENT_ID` | 既存 App A を client ID で再利用する場合 |
| `MCP_OAUTH_CLIENT_ID` | 既存 App B を client ID で再利用する場合 |
| `FORCE_RECREATE_MCP_CONNECTION=true` | connection と App B credential を明示的に再作成する場合 |
| `OPENAI_V1_MODEL_ENDPOINT` | 第2 Agent が直接使う `https://<target-account>.openai.azure.com/openai/v1/` |
| `OPENAI_V1_MODEL_DEPLOYMENT_NAME` | target account の model deployment 名 |
| `OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID` | target `Microsoft.CognitiveServices/accounts` resource ID。RBAC scope に使用 |

`MCP_CONNECTION_NAME` は 3～33 文字で、英数字、`_`、`-` のみを使用する。

### 4.4 Bicep 出力

| 変数 | 内容 |
|---|---|
| `AZURE_LOCATION` | 配置リージョン |
| `AZURE_RESOURCE_GROUP` | 作成した resource group |
| `AZURE_FUNCTION_NAME` | Function App 名 |
| `SERVICE_MCP_NAME` | azd Function service 名 |
| `SERVICE_MCP_RESOURCE_GROUP` | Function resource group |
| `MCP_FUNCTION_URL` | `https://<function>.azurewebsites.net/runtime/webhooks/mcp` |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Application Insights connection string |
| `FUNCTION_STORAGE_AUTH_MODE` | 既定は `managedIdentity` |

### 4.5 postprovision 出力

| 変数 | 内容 |
|---|---|
| `MCP_API_APP_CLIENT_ID` | App A application/client ID |
| `MCP_API_APP_OBJECT_ID` | App A object ID |
| `MCP_API_IDENTIFIER_URI` | `api://<AppA-client-id>` |
| `MCP_SCOPE_ID` | delegated scope ID |
| `MCP_OAUTH_CLIENT_ID` | App B application/client ID |
| `MCP_OAUTH_CLIENT_APP_OBJECT_ID` | App B object ID |
| `MCP_PROJECT_CONNECTION_ID` | connection の完全 ARM resource ID |
| `MCP_OAUTH_REDIRECT_URI` | Foundry が払い出した OAuth redirect URL |

### 4.6 postdeploy 出力

| 変数 | 内容 |
|---|---|
| `TOOLBOX_VERSION` | materialize された Toolbox version |
| `TOOLBOX_ENDPOINT` | versioned Toolbox MCP endpoint |
| `HOSTED_AGENT_VERSION` | active になった Agent version |
| `HOSTED_AGENT_ENDPOINT` | Hosted Agent Responses endpoint |
| `OPENAI_V1_HOSTED_AGENT_VERSION` | 有効時の第2 Agent version |
| `OPENAI_V1_HOSTED_AGENT_ENDPOINT` | 有効時の第2 Agent Responses endpoint |
| `OPENAI_V1_HOSTED_AGENT_PRINCIPAL_ID` | target model account に RBAC を付与した runtime identity |

`CLIENT_SECRET` を含む名前は `set_azd_env()` が拒否する。App B secret 用の azd 変数は存在しない。

---

## 5. Microsoft Entra 2-App 仕様

### 5.1 App A — MCP API resource application

| 設定 | 値 |
|---|---|
| 既定表示名 | `mcp-func-api` |
| `signInAudience` | `AzureADMyOrg` |
| Application ID URI | `api://<AppA-client-id>` |
| `requestedAccessTokenVersion` | `1` |
| delegated scope | `access_as_user`、type=`User`、enabled |
| redirect URI | なし |
| implicit grant | access token / ID token ともに disabled |
| secret | なし |

`requestedAccessTokenVersion=1` は scope URI と同じ `api://<AppA-client-id>` audience を保持するために使用する。既存 App A に異なる enabled scope がある場合、Graph の制約に従い一度 disabled にしてから現在の scope に置き換える。

### 5.2 App B — Foundry OAuth confidential client

| 設定 | 値 |
|---|---|
| 既定表示名 | `foundry-mcp-oauth-client` |
| `signInAudience` | `AzureADMyOrg` |
| delegated permission | App A / `access_as_user` |
| client type | confidential Web client |
| redirect URI | connection 作成後、Foundry redirect URL を Web URI として登録 |
| implicit grant | access token / ID token ともに disabled |

`offline_access` と `openid` は connection の authorization request scope として指定する。App B の `requiredResourceAccess` には App A の delegated scope を登録する。

### 5.3 Service principals と admin consent

1. App A と App B の service principal を作成または再利用する。
2. App B service principal を client、App A service principal を resource とする `oauth2PermissionGrant` を作成する。
3. `consentType=AllPrincipals`、scope=`access_as_user` として tenant-wide admin consent を付与する。
4. 既存 grant がある場合は必要な scope を追加し、重複作成しない。

admin consent 済みでも、Foundry が利用者ごとの OAuth credential を作成するため、初回 tool 利用時の `oauth_consent_request` とサインインは必要になる。

### 5.4 Client secret の取り扱い

- connection を新規作成または強制再作成するときだけ、Microsoft Graph `addPassword` で App B secret を生成する。
- 有効期間は 365 日。
- secret は `azd ai connection create --client-secret` に一時的に渡す。
- secret をソース、`.env`、azd environment、ログ、Hosted Agent environment に書かない。
- CLI 呼び出し後、Python 側の参照を `finally` で破棄する。
- Foundry connection が credential を保管し、通常の ARM GET では credential object を返さないことを実環境で確認済み。
- `FORCE_RECREATE_MCP_CONNECTION=true` による rotation 後は、動作確認後に App B の不要になった古い password credential を管理者が整理する。

---

## 6. Azure Functions MCP サーバー

### 6.1 Runtime と transport

| 項目 | 値 |
|---|---|
| Function runtime | Python 3.13 / Functions extension `~4` |
| Hosting plan | Flex Consumption `FC1` |
| Programming model | Azure Functions Python v2 |
| MCP binding | `azure-functions==2.2.0` / `mcpToolTrigger` |
| Transport | Streamable HTTP |
| MCP path | `/runtime/webhooks/mcp` |
| Functions system key | disabled (`webhookAuthorizationLevel=Anonymous`) |
| Health endpoint | なし |

MCP tools は Functions decorators で登録する。

```python
app = func.FunctionApp()

@app.mcp_tool()
def who_am_i(context: MCPToolContext) -> str:
  principal = require_principal_from_mcp_context(context)
  return json.dumps(principal_result(principal))
```

`host.json` は `Microsoft.Azure.Functions.ExtensionBundle` v4 と `extensions.mcp` を使用する。MCP extension の system key を `Anonymous` にする理由は endpoint の匿名公開ではなく、Functions key と Entra OAuth の二重認証を避けるためである。外側の Easy Auth がすべての MCP request を認証する。

### 6.2 Easy Auth

Easy Auth は Bicep ではなく、App A の client ID が確定した **postprovision** で ARM `authsettingsV2` を設定する。

| 設定 | 値 |
|---|---|
| Provider | Microsoft Entra ID |
| `clientId` | App A client ID |
| issuer | `https://login.microsoftonline.com/<tenant-id>/v2.0` |
| allowed audiences | `api://<AppA-client-id>` と `<AppA-client-id>` |
| allowed client applications | App B client ID のみ |
| `requireAuthentication` | `true` |
| `unauthenticatedClientAction` | `Return401` |
| HTTPS | required |
| Easy Auth token store | disabled |

未認証の `initialize`、`tools/list`、`tools/call` はすべて Easy Auth が Function host 到達前に HTTP 401 で拒否する。401 には `WWW-Authenticate` と MCP Protected Resource Metadata (PRM) URL が含まれる。

Function App settings:

| Setting | 値 |
|---|---|
| `AZURE_TENANT_ID` | configured tenant ID |
| `MCP_ALLOWED_TENANT_ID` | configured tenant ID |
| `MCP_API_APP_CLIENT_ID` | App A client ID |
| `MCP_ALLOWED_AUDIENCES` | identifier URI と bare client ID |
| `MCP_SCOPE_NAME` | `access_as_user` |
| `MCP_ALLOWED_SCOPES` | `access_as_user` |
| `WEBSITE_AUTH_PRM_DEFAULT_WITH_SCOPES` | `api://<AppA-client-id>/access_as_user` |
| `AzureFunctionsJobHost__extensions__mcp__system__webhookAuthorizationLevel` | `Anonymous` |

### 6.3 Tool trigger 内の defense in depth

Easy Auth が認証した request の `X-MS-CLIENT-PRINCIPAL` は、MCP extension により `MCPToolContext.transport.properties.headers` へ伝達される。各 tool trigger は `require_principal_from_mcp_context()` を呼び、次を再検証する。

1. `tid` が `MCP_ALLOWED_TENANT_ID` と一致する。
2. delegated scopes に `MCP_ALLOWED_SCOPES` の少なくとも1つがある。
3. stable user object identifier `oid` がある。

principal header がない、malformed、tenant/scope/oid が不正な場合は tool function が fail closed する。application code は raw `Authorization` bearer token を読み取らず、Easy Auth principal のみを使用する。

### 6.4 公開 tools

| Tool | 仕様 |
|---|---|
| `who_am_i` | Easy Auth principal から `identity_provider`、`user_id`、`user_name`、`tenant_id` を返す |
| `echo_as_user` | 最大 4,000 文字の message と検証済み caller identity を返す |

両 tool は `mcpToolTrigger` として Functions host に index される。`echo_as_user.message` は required string property として MCP schema に公開される。

---

## 7. Azure インフラ仕様

### 7.1 Bicep scope と resources

`infra/main.bicep` は subscription scope で resource group を作成し、次を配置する。

- Azure Functions Flex Consumption plan (`FC1`)
- Linux Function App / Python 3.13
- StorageV2 `Standard_LRS`
- User-assigned managed identity (UAMI)
- Virtual network と subnets
- Blob / Queue / Table private endpoints
- Blob / Queue / Table private DNS zones と VNet links
- Log Analytics workspace
- Application Insights
- deployment package container `app-package`

### 7.2 Function scale と ingress

| 項目 | 値 |
|---|---|
| Instance memory | 2,048 MB |
| Maximum instances | 20 |
| HTTPS only | enabled |
| HTTP/2 | enabled |
| Minimum TLS | 1.2 |
| FTPS | disabled |
| Function public network access | enabled |
| VNet route all | enabled |

Foundry から MCP endpoint を到達可能にするため Function ingress は public のままにする。storage data plane は private endpoint に限定する。

### 7.3 Storage security

既定の `useManagedIdentityForStorage=true` では次を適用する。

- Shared Key access disabled。
- `defaultToOAuthAuthentication=true`。
- public network access disabled、network ACL default deny。
- Function UAMI で host storage と deployment storage を利用。
- UAMI に Storage Blob Data Owner と Storage Blob Data Contributor を assignment。
- Blob / Queue / Table endpoint を private endpoint 化。
- Blob soft delete retention 7 日。

Function は `AzureWebJobsStorage__credential=managedidentity` と service-specific URI を使用する。Flex deployment storage も同じ UAMI を使用する。

### 7.4 Function package

`azure.yaml` は Function service に `remoteBuild: false` を指定する。`prepackage` hook が `uv` を使用して Linux x86_64 / Python 3.13 dependencies を次へ配置する。

```text
src/mcp_server/.python_packages/lib/site-packages
```

Function App には次を設定する。

```text
AzureFunctionsJobHost__extensions__mcp__system__webhookAuthorizationLevel=Anonymous
PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages
```

---

## 8. Foundry OAuth2 connection

### 8.1 Connection definition

| Property | 値 |
|---|---|
| name | `mcpconn` |
| category / kind | `RemoteTool` / `remote-tool` |
| target | `${MCP_FUNCTION_URL}` |
| auth type | `OAuth2` |
| client ID | App B client ID |
| client secret | App B の一時生成 secret |
| authorization URL | `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/authorize` |
| token URL | `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token` |
| refresh URL | token URL と同じ |
| scopes | App A scope、`offline_access`、`openid` |

実装が使用する CLI 形状:

```powershell
azd ai connection create mcpconn `
  --kind remote-tool `
  --target $MCP_FUNCTION_URL `
  --auth-type oauth2 `
  --authorization-url "https://login.microsoftonline.com/$AZURE_TENANT_ID/oauth2/v2.0/authorize" `
  --token-url "https://login.microsoftonline.com/$AZURE_TENANT_ID/oauth2/v2.0/token" `
  --refresh-url "https://login.microsoftonline.com/$AZURE_TENANT_ID/oauth2/v2.0/token" `
  --client-id $MCP_OAUTH_CLIENT_ID `
  --client-secret $EphemeralSecret `
  --scopes "api://$MCP_API_APP_CLIENT_ID/$MCP_SCOPE_NAME,offline_access,openid" `
  --project-endpoint $FOUNDRY_PROJECT_ENDPOINT `
  --force `
  --no-prompt
```

OAuth protocol 上の複数 scope は空白区切りである。一方、検証済みの `microsoft.foundry` extension の `--scopes` 入力はカンマ区切りを受け取り、connection には3要素の配列として保存する。実際の authorization URL では正しい OAuth scope list に変換される。

### 8.2 Reuse と rotation

既存 connection は次が一致する場合に再利用する。

- `authType=OAuth2`
- `category=RemoteTool`
- target URL
- App B client ID（credential metadata が取得可能な場合）
- App A requested scope
- `offline_access`
- Foundry redirect URL が存在する

`FORCE_RECREATE_MCP_CONNECTION=true` の場合は一致していても新しい App B secret で再作成する。

### 8.3 Redirect URI

connection 作成後、ARM connection resource を最大10回、2秒間隔で取得し、次のいずれかを読む。

- `properties.redirectUrl`
- `properties.oauthRedirectUrl`

取得した URL を App B の `web.redirectUris` に追加する。URL は connection ごとに生成され、`MCP_OAUTH_REDIRECT_URI` として azd environment に保存される。

```text
https://global.consent.azure-apim.net/redirect/<connection-specific-id>
```

---

## 9. Foundry Toolbox

### 9.1 作成方式

Toolbox は connection attachment から作成する。

```yaml
description: Custom OAuth passthrough tools hosted on Azure Functions
connections:
  - name: mcpconn
```

`postdeploy` は `.azure/toolbox.oauth.generated.yaml` を一時生成し、次を実行後に削除する。

```powershell
azd ai toolbox create agent-tools `
  --from-file .azure/toolbox.oauth.generated.yaml `
  --project-endpoint $FOUNDRY_PROJECT_ENDPOINT `
  --no-prompt `
  --output json
```

Generic Toolbox REST create では connection attachment から MCP tool metadata が materialize されなかったため、現在の unified Foundry CLI を使用する。

### 9.2 Idempotency

1. 既存 Toolbox と default version を GET する。
2. connection name/full ARM ID または materialize 済み MCP tool の URL/connection ID を照合する。
3. 一致すれば version を再利用する。
4. stale なら Toolbox を削除して CLI で再作成する。
5. `TOOLBOX_VERSION` と versioned `TOOLBOX_ENDPOINT` を azd env に保存する。

実環境で materialize された tool:

| Property | 値 |
|---|---|
| Toolbox | `agent-tools`, version `1` |
| tool type | `mcp` |
| server label | `mcpconn` |
| server URL | Function `/runtime/webhooks/mcp` |
| project connection | `mcpconn` の完全 ARM ID |

---

## 10. Hosted Agent

### 10.1 Agent Framework 実装

`src/hosted_agent/main.py` は次で構成する。

```python
credential = DefaultAzureCredential()
toolbox = FoundryToolbox(credential)
client = FoundryChatClient(
    project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
    model=os.environ["AZURE_AI_MODEL_DEPLOYMENT_NAME"],
    credential=credential,
)
agent = Agent(
    client=client,
    tools=toolbox,
    default_options={"store": False},
)
await ResponsesHostServer(agent).run_async()
```

`FoundryToolbox` は `TOOLBOX_ENDPOINT` を解決し、Hosted Agent identity で Toolbox に認証し、Foundry の call ID を委任呼び出しへ伝達する。conversation state は hosting platform が管理するため、Agent Framework 側は `store=False` とする。

`FOUNDRY_PROJECT_ENDPOINT` は Hosted Agent platform が自動注入する。deployment metadata には model deployment と Toolbox endpoint のみを明示する。

### 10.2 Dependencies

```text
agent-framework-foundry
agent-framework-foundry-hosting>=1.0.0a260630
azure-identity>=1.23,<2
python-dotenv>=1.1,<2
```

### 10.3 Source ZIP

`postdeploy` は次の2ファイルだけを ZIP root に格納する。

```text
mcp-passthrough-agent.zip
├─ main.py
└─ requirements.txt
```

- ZIP entry timestamp は `2020-01-01 00:00:00` に固定。
- permission は `0644`。
- compression は DEFLATE。
- ZIP SHA-256 を `x-ms-code-zip-sha256` で送る。
- dependencies は Foundry の `remote_build` がインストールする。

### 10.4 Deployment metadata

```json
{
  "definition": {
    "kind": "hosted",
    "protocol_versions": [
      { "protocol": "responses", "version": "2.0.0" }
    ],
    "cpu": "1",
    "memory": "2Gi",
    "code_configuration": {
      "runtime": "python_3_13",
      "entry_point": ["python", "main.py"],
      "dependency_resolution": "remote_build"
    },
    "environment_variables": {
      "AZURE_AI_MODEL_DEPLOYMENT_NAME": "<existing-deployment>",
      "TOOLBOX_ENDPOINT": "<versioned-toolbox-endpoint>"
    }
  }
}
```

`src/hosted_agent/agent.yaml` は参照 manifest であり、現在の extension は直接 consume しない。`postdeploy.py` が同等の REST metadata を生成する。

### 10.5 REST deployment

| 操作 | Endpoint |
|---|---|
| Create | `POST <project>/agents?api-version=2025-11-15-preview` |
| Update | `POST <project>/agents/<name>?api-version=2025-11-15-preview` |
| Poll | `GET <project>/agents/<name>/versions/<version>?api-version=2025-11-15-preview` |
| Invoke | `<project>/agents/<name>/endpoint/protocols/openai/responses?api-version=v1` |

Mutating request headers:

```text
Foundry-Features: CodeAgents=V1Preview,HostedAgents=V1Preview
x-ms-code-zip-sha256: <sha256>
x-ms-agent-name: <name>       # Create のみ
```

body は `metadata` (`application/json`) と `code` (`application/zip`) の multipart/form-data。Create 競合時の HTTP 409 は Update として再試行する。version が `active` になるまで5秒間隔、既定900秒で poll し、`failed` は即時エラーにする。

Foundry source-code deployment は content-addressable versioning を使用するため、ZIP hash と definition が同一なら既存 latest version が再利用される。

### 10.6 ローカル実行との差異

ローカルで `python main.py` を実行しても Foundry Gateway の user context と call ID は付与されない。Custom OAuth passthrough の E2E はデプロイ済み Hosted Agent endpoint から検証する。

### 10.7 Optional OpenAI v1 Hosted Agent

`DEPLOY_OPENAI_V1_HOSTED_AGENT=true` の場合、[src/hosted_agent_openai_v1/main.py](src/hosted_agent_openai_v1/main.py) を別 Hosted Agent として配置する。この Agent と primary Agent の差分は model client のみで、同じ Toolbox と Custom OAuth passthrough を使用する。

```python
credential = DefaultAzureCredential()
model_token_provider = get_bearer_token_provider(
  credential,
  "https://ai.azure.com/.default",
)
toolbox = FoundryToolbox(credential)
client = OpenAIChatClient(
  model=os.environ["OPENAI_V1_MODEL_DEPLOYMENT_NAME"],
  base_url=os.environ["OPENAI_V1_MODEL_ENDPOINT"],
  credential=model_token_provider,
)
agent = Agent(
  client=client,
  tools=toolbox,
  default_options={"store": False},
)
await ResponsesHostServer(agent).run_async()
```

設計上の制約:

- model client は `FOUNDRY_PROJECT_ENDPOINT` や `FoundryChatClient` を使用しない。
- `OPENAI_V1_MODEL_ENDPOINT` は HTTPS かつ `/openai/v1/` で終わる full endpoint。API Management などの path prefix を含めてもよい。
- `model` には model family 名ではなく target account の deployment 名を渡す。
- target deployment は OpenAI Responses API をサポートする必要がある。
- model API key は使用しない。Hosted Agent runtime identity から `https://ai.azure.com/.default` token を取得する。
- target model account は hosting project と同一 Entra tenant に置く。
- postdeploy は Agent が `active` になった後、`instance_identity.principal_id` に target account scope の `Cognitive Services User` を付与する。
- role assignment には target account で `Microsoft.Authorization/roleAssignments/write` が必要で、反映に数分かかる場合がある。

第2 Agent の source ZIP も `main.py` と `requirements.txt` の deterministic flat ZIP で、Python 3.13 `remote_build` を使用する。依存関係は次のとおり。

```text
agent-framework-openai>=1.10.1,<2
agent-framework-foundry-hosting>=1.0.0a260630
azure-identity>=1.23,<2
python-dotenv>=1.1,<2
```

---

## 11. API version 管理

Preview API version は `hooks/common.py` に集約する。

| 定数 | 値 | 用途 |
|---|---|---|
| `GRAPH_ROOT` | `https://graph.microsoft.com/v1.0` | Entra Apps / SP / grants |
| `ARM_CONNECTION_API_VERSION` | `2025-04-01-preview` | Foundry project connection ARM resource |
| `ARM_PROJECT_API_VERSIONS` | `2025-06-01`, `2025-04-01-preview` | Existing project ARM resolution fallback |
| `FOUNDRY_API_VERSION` | `v1` | Toolbox と Agent invoke endpoint |
| `HOSTED_AGENT_API_VERSION` | `2025-11-15-preview` | Hosted Agent source deployment |
| `HOSTED_AGENT_FEATURES` | `CodeAgents=V1Preview,HostedAgents=V1Preview` | Preview feature gate |

Function App settings と Easy Auth の ARM API は `2024-04-01` を使用する。

---

## 12. `azd up` オーケストレーション

### 12.1 `azure.yaml`

- Function service: `src/mcp_server`
- host: `function`
- language: `python`
- `remoteBuild: false`
- POSIX shell と Windows PowerShell の両 hook wrapper を定義

### 12.2 実行順序

既定の `azd up` workflow は package、provision、deploy の順に進む。本リポジトリでは次の hook が対応する。

1. **prepackage**
  - Linux x86_64 / Python 3.13 dependencies を `.python_packages` へ bundle。
2. **preprovision**
   - azd version と Foundry extension capability を確認。
   - subscription、tenant、project endpoint、model を検証。
   - `Microsoft.App` provider を必要に応じ登録。
   - default values を azd env に設定。
   - `FOUNDRY_PROJECT_RESOURCE_ID` を検証または自動解決。
3. **provision**
   - Bicep で resource group、Function、storage、network、monitoring、RBAC を作成。
4. **postprovision**
   - App A / App B と service principals を作成または再利用。
   - delegated scope と admin consent を設定。
   - Foundry OAuth2 connection を作成または再利用。
   - redirect URI を App B へ登録。
    - Easy Auth `Return401`、App B client allow-list、PRM scope を確定。
5. **deploy**
   - bundle 済み Function package を Flex Function へ配置。
6. **postdeploy**
  - ARM で `who_am_i` と `echo_as_user` の trigger index を確認。
  - 匿名 `initialize` が HTTP 401 になることを確認。
   - Toolbox を作成または再利用。
  - Primary Hosted Agent source ZIP を配置し、`active` まで待機。
  - 有効時は OpenAI v1 Hosted Agent を配置し、target model account の `Cognitive Services User` を runtime identity に付与。

個別復旧時は次を実行できる。

```powershell
azd hooks run preprovision --platform windows -e <environment>
azd hooks run postprovision --platform windows -e <environment>
azd deploy -e <environment> --no-prompt
azd hooks run postdeploy --platform windows -e <environment>
```

---

## 13. デプロイ手順

### 13.1 Extension と認証

```powershell
azd config set alpha.extensions on
azd extension install microsoft.foundry

azd auth login --tenant-id <tenant-id>
az login --tenant <tenant-id>
```

`az` token が利用できない場合、hook は `azd auth token` へ fallback する。

### 13.2 Environment

```powershell
azd env new <environment-name>
Copy-Item .env.example .env
# .env の placeholder を実環境値へ置換
azd env set --file .env
```

`.env` と `.azure/` は `.gitignore` で除外する。`FOUNDRY_PROJECT_RESOURCE_ID` は endpoint から自動解決できない場合のみ `.env` で指定する。App ID、object ID、scope ID、redirect URI、connection ID、Toolbox endpoint、Hosted Agent endpoint、Application Insights connection string は Bicep/hooks が生成するため、公開用 `.env.example` に実値を記録しない。

第2 Agent を有効化する場合は `.env` の optional block を設定する。

```dotenv
DEPLOY_OPENAI_V1_HOSTED_AGENT=true
OPENAI_V1_HOSTED_AGENT_NAME=mcp-openai-v1-agent
OPENAI_V1_MODEL_ENDPOINT=https://<target-account>.openai.azure.com/openai/v1/
OPENAI_V1_MODEL_DEPLOYMENT_NAME=<target-model-deployment-name>
OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID=/subscriptions/<target-subscription-id>/resourceGroups/<target-resource-group>/providers/Microsoft.CognitiveServices/accounts/<target-account>
```

### 13.3 一括実行

```powershell
azd up
```

### 13.4 Connection credential rotation

```powershell
azd env set FORCE_RECREATE_MCP_CONNECTION true
azd up
azd env set FORCE_RECREATE_MCP_CONNECTION false
```

rotation の確認後、App B に残る superseded password credential を Entra 管理者が削除する。

---

## 14. テストと検証

### 14.1 Static / unit validation

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest
python -m ruff check .
az bicep build --file infra/main.bicep --stdout | Out-Null
```

2026-07-15 時点:

- pytest: **32 tests pass**
- Ruff: pass
- Bicep build: pass

Unit tests は principal decode、MCPToolContext transport header、tenant/scope/oid validation、実 `mcpToolTrigger` binding schema、Easy Auth `Return401` / App B allow-list / PRM、secret persistence guard、OAuth2 connection match、Toolbox match、deterministic Agent ZIP、OpenAI v1 endpoint/account ID validation、Agent identity RBAC、および公開設定ファイルの固有情報 guard を含む。

### 14.2 Function trigger indexing

```powershell
$FunctionName = (azd env get-value AZURE_FUNCTION_NAME -e <environment>).Trim()
$ResourceGroup = (azd env get-value AZURE_RESOURCE_GROUP -e <environment>).Trim()

az functionapp function list `
  --name $FunctionName `
  --resource-group $ResourceGroup `
  --query '[].name' `
  -o tsv
```

期待値は `who_am_i` と `echo_as_user` の2 function。

### 14.3 未認証 MCP request

```powershell
$McpUrl = (azd env get-value MCP_FUNCTION_URL -e <environment>).Trim()
$Requests = @(
  @{
    id = 1
    method = "initialize"
    params = @{
      protocolVersion = "2025-06-18"
      capabilities = @{}
      clientInfo = @{ name = "e2e-probe"; version = "1.0" }
    }
  },
  @{ id = 2; method = "tools/list"; params = @{} },
  @{
    id = 3
    method = "tools/call"
    params = @{ name = "who_am_i"; arguments = @{} }
  }
)

foreach ($Request in $Requests) {
  $Body = @{
    jsonrpc = "2.0"
    id = $Request.id
    method = $Request.method
    params = $Request.params
  } | ConvertTo-Json -Depth 8 -Compress

  $Response = Invoke-WebRequest `
    -Uri $McpUrl `
    -Method Post `
    -ContentType "application/json" `
    -Headers @{ Accept = "application/json, text/event-stream" } `
    -Body $Body `
    -SkipHttpErrorCheck

  "{0}: HTTP {1}" -f $Request.method, $Response.StatusCode
}
```

`initialize`、`tools/list`、`tools/call` の期待値はすべて HTTP **401**。`WWW-Authenticate` header は App A scope と `resource_metadata` URL を含む。

### 14.4 Easy Auth 構成

```powershell
$Auth = az rest --method get --url `
  "https://management.azure.com/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Web/sites/<app>/config/authsettingsV2/list?api-version=2024-04-01" |
  ConvertFrom-Json

$Auth.properties.globalValidation
$Auth.properties.identityProviders.azureActiveDirectory.validation
```

期待値:

- `requireAuthentication=true`
- `unauthenticatedClientAction=Return401`
- allowed audiences に App A identifier URI
- `allowedClientApplications` に App B client ID のみ
- Easy Auth token store disabled

### 14.5 Hosted Agent E2E

```powershell
$Environment = "<environment-name>"
$AgentEndpoint = (azd env get-value HOSTED_AGENT_ENDPOINT -e $Environment).Trim()

azd ai agent invoke `
  --agent-endpoint $AgentEndpoint `
  --new-session `
  --new-conversation `
  --timeout 600 `
  --output raw `
  "Call mcpconn.who_am_i exactly once. Return the complete result."
```

初回は SSE に次が返る。

```text
type: oauth_consent_request
server_label: mcpconn
consent_link: https://...consent.azure-apim.net/login?data=...
```

`consent_link` をブラウザーで開き、同一 tenant の利用者でサインインする。完了後、同じコマンドを再実行する。公式 Responses API で同一応答を継続する場合は `previous_response_id` を使用できるが、CLI の新規 conversation からの再呼び出しでも per-user connection credential が再利用されることを確認済み。

成功条件:

- `name=mcpconn___who_am_i` の `function_call`
- `function_call_output` が存在
- `event: response.completed`
- `identity_provider=aad`
- 期待した `tenant_id` と `user_id`

required parameter を持つ2つ目の trigger は次で検証する。

```powershell
azd ai agent invoke `
  --agent-endpoint $AgentEndpoint `
  --new-session `
  --new-conversation `
  --timeout 600 `
  --output raw `
  "Call mcpconn.echo_as_user exactly once with message 'authenticated-trigger-test'. Return the complete result."
```

成功時は `mcpconn___echo_as_user` の `function_call` と、message および delegated caller identity を含む `function_call_output` が返る。

---

## 15. 匿名化済み実環境 E2E 検証記録（2026-07-15）

公開用文書では、subscription、tenant、Entra application、user、resource、endpoint の実値を記録しない。値は `.env` または `.azure/<environment>/.env` にのみ保持し、どちらも Git 管理対象外とする。

### 15.1 Environment

| 項目 | 値 |
|---|---|
| azd environment | `<environment-name>` |
| Subscription | `AZURE_SUBSCRIPTION_ID` で指定 |
| Tenant | `AZURE_TENANT_ID` で指定 |
| Region | `AZURE_LOCATION` で指定 |
| Foundry project | `FOUNDRY_PROJECT_ENDPOINT` で指定 |
| Model deployment | `AZURE_AI_MODEL_DEPLOYMENT_NAME` で指定 |
| Function runtime | Python 3.13 / Functions MCP extension |
| Function endpoint | `MCP_FUNCTION_URL` として deployment から生成 |

### 15.2 OAuth resources

| 項目 | 値 |
|---|---|
| App A client ID | `MCP_API_APP_CLIENT_ID` として postprovision から生成 |
| App B client ID | `MCP_OAUTH_CLIENT_ID` として postprovision から生成 |
| Scope | `api://<mcp-api-app-client-id>/access_as_user` |
| Additional scopes | `offline_access`, `openid` |
| Connection | `mcpconn`, `RemoteTool`, `OAuth2` |
| Toolbox | `agent-tools`, version `1` |
| Hosted Agent | `mcp-passthrough-agent`, version `1`, `active` |
| Agent runtime | `python_3_13`, Responses `2.0.0`, remote build |

### 15.3 Confirmed results

- `who_am_i` と `echo_as_user` が `mcpToolTrigger` として index。
- 匿名 `initialize` / `tools/list` / `tools/call` はすべて HTTP 401。
- `WWW-Authenticate` に App A scope と PRM URL を返却。
- Easy Auth は `Return401`、App B client ID allow-list、App A audience で全 MCP request を認証。
- Functions MCP system key は `Anonymous` とし、Entra OAuth のみを transport 認証として使用。
- connection は3 scope を配列で保存。
- connection target は `/runtime/webhooks/mcp`。
- connection の通常 ARM GET は credential object を返さない。
- redirect URL を App B Web redirect URI に登録。
- Toolbox が connection から MCP tool を materialize。
- Hosted Agent version 1 が `active`。
- 初回 Agent invocation が有効な `oauth_consent_request` を返却。
- consent 後に `mcpconn___who_am_i` の実 tool call が成功。
- `mcpconn___echo_as_user` に required `message` を渡す実 tool call も成功。
- Function まで到達した delegated identity:

```json
{
  "identity_provider": "aad",
  "user_id": "<user-object-id>",
  "user_name": "<user-display-name>",
  "tenant_id": "<tenant-id>"
}
```

Optional OpenAI v1 Agent も匿名化済み実環境で検証した。

- 元の hosting project と Toolbox を維持して version 1 が `active`。
- 別 Foundry account の OpenAI v1 Responses API から model 応答を取得。
- runtime identity に target account scope の `Cognitive Services User` を付与。
- 第2 Agent 用 OAuth consent 後、共通 Toolbox の `mcpconn___who_am_i` が delegated identity で成功。
- model endpoint を path prefix 付き API Management gateway に変更後、version 2 が `active`。
- gateway 経由の model-only 応答と共通 Toolbox の delegated `mcpconn___who_am_i` がともに成功。

別 account と gateway の実 endpoint、deployment、resource ID、runtime principal は公開記録に含めない。

`UserEntraToken` 接続で発生した `obotoken` の `Audience for incoming token is incorrect` は、この Custom OAuth2 connection では発生しなかった。

---

## 16. セキュリティと運用

1. **Raw bearer token**
   - application code は raw bearer token を受理、保存、ログ出力しない。
   - Easy Auth が検証し、コードは `X-MS-CLIENT-PRINCIPAL` のみを信頼する。
2. **Claim validation**
   - `tid`、delegated `scp`、`oid` を全 authenticated MCP request で検証する。
3. **All requests authenticated**
  - `initialize`、`tools/list`、`tools/call` を含む全 MCP protocol request を Easy Auth が認証する。
  - 各 tool は `MCPToolContext` の principal claims を再検証する。
4. **Secret**
   - App B secret は一時生成し、Foundry connection 以外へ永続化しない。
   - source、azd env、logs、Hosted Agent env へ保存しない。
5. **Token store**
   - Easy Auth token store は disabled。
   - per-user OAuth credentials は Foundry が管理する。
6. **Least privilege**
   - end user は `Foundry Agent Consumer` を使用する。
   - App B permission は MCP API `access_as_user` に限定する。
7. **Storage**
   - 既定は Shared Key disabled、UAMI、private endpoints。
8. **Versioning**
   - Hosted Agent は content-addressable immutable versions。変更時は新 version を作成または既存同一 version を再利用する。
9. **Cleanup**
   - `azd down` は Bicep 管理 Azure resources を削除する。
   - 既存 Foundry project 内の connection、Toolbox、Hosted Agent、および Entra Apps は共有外部 resource のため自動削除しない。

---

## 17. トラブルシュート

### 17.1 Toolbox に tool がない

確認項目:

- ARM function list に `who_am_i` と `echo_as_user` が存在する。
- 匿名 `initialize` が HTTP 401 と `WWW-Authenticate` を返す。
- Easy Auth が `Return401` で、PRM scope が設定されている。
- 利用者が consent を完了し、認証付き `tools/list` が成功する。
- connection target が現在の `MCP_FUNCTION_URL`。
- `postdeploy` を再実行し、stale Toolbox を CLI で再作成する。

### 17.2 `oauth_consent_request` が返らない

- connection が `authType=OAuth2` か確認する。
- prompt で `mcpconn.who_am_i` を明示し、tool call を発生させる。
- 古い `delegated-mcp-connection` / `UserEntraToken` tool を呼んでいないか確認する。
- Agent が現在の `TOOLBOX_ENDPOINT` を使用しているか確認する。

### 17.3 Consent loop / redirect error

- connection の `redirectUrl` または `oauthRedirectUrl` を確認する。
- App B の Web redirect URI に同じ URL があるか確認する。
- App B client ID と connection client ID が一致するか確認する。
- scopes に App A scope、`offline_access`、`openid` があるか確認する。
- 認証 URL の tenant ID と利用者が所属する Foundry tenant が一致するか確認する。

### 17.4 Tool claim validation が失敗する

error message ごとに確認する。

| Message | 原因 |
|---|---|
| `authenticated principal is missing` | token が付与されていない、または Easy Auth principal がない |
| `tenant not allowed` | `tid` が configured tenant と不一致 |
| `required delegated scope missing` | `scp` に `access_as_user` がない |
| `user object identifier missing` | `oid` がない application token 等 |
| principal decode error | malformed/spoofed principal header |

### 17.5 `Audience for incoming token is incorrect`

このエラーが `obotoken` から返る場合、旧 `UserEntraToken` connection を使用している。現在の解決方式は App B custom OAuth と App A scope を持つ `mcpconn` である。

Function 側で 401 になる場合は次を照合する。

- connection scope: `api://<AppA>/<scope>`
- token `aud`: `api://<AppA>`
- Easy Auth allowed audiences: `api://<AppA>` と `<AppA>`

### 17.6 MCP initialization が cancel される

Hosted Agent preview runtime で一時的に `MCP server failed to initialize: Cancelled via cancel scope ...` が発生した場合:

1. ARM function list で MCP tool triggers の index を確認する。
2. Function へ匿名 `initialize` を送信し、期待どおり HTTP 401 になることを確認する。
3. Agent の session と conversation を両方 reset して再試行する。

```powershell
azd ai agent invoke `
  --agent-endpoint $AgentEndpoint `
  --new-session `
  --new-conversation `
  --timeout 600 `
  --output raw `
  "Call mcpconn.who_am_i exactly once."
```

実環境ではこの再試行で正常完了した。

### 17.7 Hosted Agent が `active` にならない

- ZIP root に `main.py` と `requirements.txt` があるか確認する。
- runtime が `python_3_13` か確認する。
- dependency resolution が `remote_build` か確認する。
- version GET の `error` object を確認する。
- `HOSTED_AGENT_DEPLOY_TIMEOUT_SECONDS` を必要に応じ増やす。

### 17.8 Flex deployment storage 403

- Function UAMI の Storage role assignments を確認する。
- Blob / Queue / Table private endpoint と DNS link を確認する。
- Function VNet integration と route-all を確認する。
- Storage Shared Key を再有効化して回避せず、managed identity path を修正する。

### 17.9 Local Agent では user delegated にならない

ローカル process には Foundry Gateway の call ID と per-user OAuth context がない。`.vscode/mcp.json` の principal は MCPToolContext/tool 開発用 fixture であり、OAuth E2E の証明ではない。

---

## 18. 既知の制約

- OAuth passthrough の利用者と Foundry project は同一 tenant が必要。
- Functions MCP extension と Python MCP decorators は Preview/Beta の変更を含み得る。
- 本実装は MCP tool triggers のみを使用し、resource/prompt triggers と SSE transport は対象外。
- 未認証 discovery は対象外。全 protocol request に Foundry OAuth token が必要。
- Function ingress は Foundry から到達可能な public HTTPS endpoint。private Foundry networking は本アセットの対象外。
- Hosted Agent source deployment、Toolbox、関連 API は Preview/Beta で、schema/API version が変更され得る。
- Agent `remote_build` は Foundry 側の package restore に依存する。
- Optional OpenAI v1 Agent は target model account と同一 Entra tenant に限定する。別 tenant の service principal/RBAC provisioning は対象外。
- Optional OpenAI v1 Agent は API key fallback を持たないため、target RBAC または Entra token 取得に失敗すると model call は fail closed する。
- App B は client secret を使用する。certificate credential は未実装。
- `azd down` は Foundry/Entra の外部 resources を削除しない。
- 別ユーザーによる per-user isolation と長時間経過後の refresh は設計上対応しているが、2026-07-15 の記録は1ユーザーによる consent と直後の tool call の検証である。

---

## 19. 一次情報

- [Set up authentication for MCP tools](https://learn.microsoft.com/azure/foundry/agents/how-to/mcp-authentication)
- [Deploy a Hosted Agent from source code](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent-code)
- [Agent Framework OpenAI provider](https://learn.microsoft.com/agent-framework/agents/providers/openai)
- [Foundry Models keyless authentication](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/configure-entra-id)
- [Foundry Toolbox](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox)
- [Azure Functions MCP bindings](https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp)
- [Azure Functions MCP tool trigger](https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp-tool-trigger)
- [Configure built-in MCP authorization](https://learn.microsoft.com/azure/app-service/configure-authentication-mcp)
- [Azure Developer CLI hooks](https://learn.microsoft.com/azure/developer/azure-developer-cli/azd-extensibility)
- [MCP specification](https://modelcontextprotocol.io/specification/)
- [Azure Functions Python library](https://pypi.org/project/azure-functions/)

---

*本書は 2026-07-15 時点のリポジトリ実装、Microsoft Learn、および非公開の実環境 E2E 結果に基づく。Preview surface を更新した場合は unit tests、Bicep build、trigger indexing、未認証 HTTP 401、OAuth consent、`mcpconn.who_am_i` を再検証すること。*
