# Foundry Hosted Agent × Azure Functions MCP Custom OAuth Passthrough

既存の Microsoft Foundry プロジェクトを利用し、次の構成を `azd up` で作成します。

- Azure Functions Flex Consumption 上の Python v2 MCP tool trigger サーバー
- MCP API App と OAuth client App の分離された Microsoft Entra 2-App 構成
- App Service Easy Auth による全 MCP request の認証と tool 内 claim 再検証
- `authType=OAuth2` の Foundry Custom OAuth Identity Passthrough 接続
- MCP 接続を公開する Foundry Toolbox
- Microsoft Agent Framework Hosted Agent（Source Code ZIP / remote build）
- 任意の第2 Hosted Agent: 別 Foundry account の model を OpenAI v1 endpoint から直接利用
- Shared Key を使わない Function storage UAMI、VNet integration、Storage private endpoints

設計原本は [foundry-hosted-agent-mcp-passthrough-spec.md](foundry-hosted-agent-mcp-passthrough-spec.md) です。

> Hosted Agents、Toolbox、Custom OAuth connection、Source Code deployment、および関連 API は Preview です。本アセットは 2026 年 7 月時点の API と CLI で検証しています。

## 認証フロー

1. クライアントは Foundry Agent endpoint を呼びます。
2. Hosted Agent は agent identity と `x-agent-foundry-call-id` で Toolbox を呼びます。
3. 初回利用時、Foundry は `oauth_consent_request` と `consent_link` を返します。
4. 利用者は OAuth client App でサインインし、MCP API の `access_as_user` に同意します。
5. Foundry は利用者ごとの access token / refresh token を安全に保存します。
6. Toolbox は `aud=api://<MCP_API_APP_CLIENT_ID>` の bearer token を Function へ送ります。
7. Easy Auth が JWT を検証し、Function コードが `tid`、`scp`、`oid` を認可検証します。

Hosted Agent コンテナは生のユーザートークンを受け取りません。Function 側で OBO もしません。

## セキュリティ設計

| 項目 | 設定 |
|---|---|
| MCP API App | `api://<appId>` と `access_as_user` を公開 |
| OAuth client App | confidential Web client、MCP API delegated permission |
| client secret | Microsoft Graph 応答から Foundry 接続へメモリ内で渡すだけ。ソース、azd env、ログ、Agent env へ保存しない |
| admin consent | OAuth client App → MCP API `access_as_user` |
| redirect URI | Foundry connection が生成した URL を OAuth client App へ自動登録 |
| MCP endpoint | `/runtime/webhooks/mcp`（Streamable HTTP） |
| Easy Auth | `Return401`。`initialize`、`tools/list`、`tools/call` を含む全 request が認証必須 |
| Functions system key | `Anonymous`。key と OAuth の二重認証を避け、Entra OAuth のみ使用 |
| Tool defense in depth | `MCPToolContext` の検証済み `tid` / `scp` / `oid` を各 tool で再検証 |
| token store | Easy Auth 側は無効。Foundry が per-user OAuth credential を管理 |

## 前提条件

- Python 3.13 以上
- Azure Developer CLI 1.17.2 以上
- 統合 Foundry 拡張 `microsoft.foundry` 1.0.0-beta.1 以上
- Azure CLI 2.74 以上
- 既存 Foundry project と chat model deployment
- `az login` および `azd auth login`

Foundry 拡張:

```powershell
azd config set alpha.extensions on
azd extension install microsoft.foundry
```

必要な権限:

| 対象 | 権限 |
|---|---|
| Azure RG | `Contributor` |
| Storage RBAC 作成 | `User Access Administrator` または `Owner` |
| Foundry project | `Foundry Project Manager` |
| 第2 Agent の target model account | 同一 Entra tenant。deploy 実行者は `Owner` または `User Access Administrator` |
| Microsoft Entra | App 作成、delegated grant、admin consent が可能な管理者 |
| エンドユーザー | 同一 tenant の `Foundry Agent Consumer` 以上 |

## 初回デプロイ

[.env.example](.env.example) を `.env` にコピーし、既存 Foundry project の値を設定します。`.env` と `.azure/` は Git 管理対象外です。

```powershell
azd auth login --tenant-id <tenant-id>
azd env new <environment-name>
Copy-Item .env.example .env
# .env の placeholder を実環境値へ置換
azd env set --file .env
azd up
```

`FOUNDRY_PROJECT_RESOURCE_ID` は通常 endpoint から自動解決されます。自動解決できない場合のみ `.env` で指定します。App ID、redirect URI、Toolbox endpoint、Hosted Agent endpoint は hooks が生成するため、手動設定しません。

既定値:

| 変数 | 値 |
|---|---|
| `MCP_API_APP_NAME` | `mcp-func-api` |
| `MCP_OAUTH_CLIENT_APP_NAME` | `foundry-mcp-oauth-client` |
| `MCP_SCOPE_NAME` | `access_as_user` |
| `MCP_CONNECTION_NAME` | `mcpconn` |
| `TOOLBOX_NAME` | `agent-tools` |
| `HOSTED_AGENT_NAME` | `mcp-passthrough-agent` |

接続を意図的に再作成して client secret をローテーションする場合:

```powershell
azd env set FORCE_RECREATE_MCP_CONNECTION true
azd up
azd env set FORCE_RECREATE_MCP_CONNECTION false
```

## `azd up` の処理

1. 入力、tenant、subscription、既存 Foundry project、CLI capability を検証します。
2. Function、Storage、UAMI/RBAC、VNet、private endpoints、monitoring を作成します。
3. MCP API App と OAuth client App を作成または再利用します。
4. delegated permission と admin consent を設定します。
5. 一時 client secret で Foundry OAuth2 connection を作成します。
6. connection の redirect URL を OAuth client App へ登録します。
7. Easy Auth を `Return401`、MCP audience、OAuth client allow-list、PRM scope で構成します。
8. Linux Python 3.13 dependencies をローカル bundle して Flex Function へ配置します。
9. Toolbox を connection attachment から作成します。
10. Primary Hosted Agent の deterministic ZIP を配置し、`active` まで待機します。
11. 有効時は OpenAI v1 Hosted Agent を配置し、その identity に target model account の `Cognitive Services User` を付与します。

## 初回同意と再送

初回の Agent 呼び出し:

```powershell
$AgentEndpoint = "https://<account>.services.ai.azure.com/api/projects/<project>/agents/mcp-passthrough-agent/endpoint/protocols/openai/responses?api-version=v1"

azd ai agent invoke `
  --agent-endpoint $AgentEndpoint `
  --new-session `
  --output raw `
  "mcpconn.who_am_i を実行してください"
```

SSE 出力中の `oauth_consent_request.consent_link` をブラウザーで開き、サインインと同意を完了します。その後、同じユーザーで Agent を再呼び出します。`offline_access` により以降は自動更新されます。

## 別 Foundry account の OpenAI v1 model を使う第2 Agent

[src/hosted_agent_openai_v1/main.py](src/hosted_agent_openai_v1/main.py) は、hosting project の `FOUNDRY_PROJECT_ENDPOINT` を model client に使用しません。`OpenAIChatClient` の `base_url` に別 account の full OpenAI v1 endpoint、`model` にその account の deployment 名を指定します。Toolbox は primary Agent と共通です。

同一 Entra tenant 内の target account を指定し、`.env` で次を有効化します。

Target deployment は OpenAI Responses API をサポートしている必要があります。
`OPENAI_V1_MODEL_ENDPOINT` は `/openai/v1/` で終わる full endpoint とし、API Management などの path prefix を含めることもできます。

```dotenv
DEPLOY_OPENAI_V1_HOSTED_AGENT=true
OPENAI_V1_HOSTED_AGENT_NAME=mcp-openai-v1-agent
OPENAI_V1_MODEL_ENDPOINT=https://<target-account>.openai.azure.com/openai/v1/
OPENAI_V1_MODEL_DEPLOYMENT_NAME=<target-model-deployment-name>
OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID=/subscriptions/<target-subscription-id>/resourceGroups/<target-resource-group>/providers/Microsoft.CognitiveServices/accounts/<target-account>
```

```powershell
azd env set --file .env
azd up
$OpenAIV1AgentEndpoint = (azd env get-value OPENAI_V1_HOSTED_AGENT_ENDPOINT).Trim()
```

認証と RBAC:

- model token: Hosted Agent managed identity + `https://ai.azure.com/.default`
- target scope: `OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID`
- role: `Cognitive Services User`（postdeploy が自動付与）
- model API key: 使用しない

Azure role assignment の反映には数分かかる場合があります。第2 Agent の設定値を省略したい場合は `DEPLOY_OPENAI_V1_HOSTED_AGENT=false` のままにします。

## ローカル開発

1. [src/mcp_server/local.settings.json.example](src/mcp_server/local.settings.json.example) を `local.settings.json` としてコピーします。
2. Azurite を起動し、[src/mcp_server](src/mcp_server) で `func start` を実行します。
3. [.vscode/mcp.json](.vscode/mcp.json) のローカルサーバーを開始します。

ローカル principal は `scp=access_as_user` を含むテスト専用値です。Foundry OAuth の E2E ではありません。

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest
python -m ruff check .
az bicep build --file infra/main.bicep
```

## 匿名化済み実環境検証（2026-07-15）

公開用文書には、subscription、tenant、Entra app、user、resource、endpoint の実値を記載しません。検証には `.env` で指定した既存 Foundry project を使用しました。

- Foundry project: `FOUNDRY_PROJECT_ENDPOINT`
- Region: `AZURE_LOCATION`
- Model: `AZURE_AI_MODEL_DEPLOYMENT_NAME`
- azd environment: `<environment-name>`

確認済み:

- Function deployment 成功
- Function runtime は Python 3.13、`who_am_i` と `echo_as_user` が `mcpToolTrigger` として index
- 未認証 `initialize` は HTTP 401 と `WWW-Authenticate` / PRM metadata URL を返す
- Easy Auth は OAuth client App ID を allow-list し、全 MCP request を認証
- OAuth2 connection `mcpconn` を作成
- scopes: `api://<mcp-api-app-client-id>/access_as_user offline_access openid`
- redirect URL を OAuth client App に登録
- ARM の通常取得では credentials は返らない
- Toolbox `agent-tools` version 1 に `mcpconn` が materialize
- Hosted Agent `mcp-passthrough-agent` version 1 が `active`
- Agent 初回呼び出しが `oauth_consent_request` と有効な Entra authorization URL を返す
- ユーザー同意後、Agent が `mcpconn.who_am_i` を実際に呼び出して正常完了
- required parameter を持つ `mcpconn.echo_as_user` も trigger 経由で正常完了
- 委任 identity の `identity_provider`、`tenant_id`、`user_id` が期待値として Function まで到達

Optional OpenAI v1 Agent も匿名化済み実環境で検証済みです。

- 元の hosting project と Toolbox を維持して version 1 が `active`
- 別 Foundry account の OpenAI v1 Responses API から model 応答を取得
- runtime identity に target account scope の `Cognitive Services User` を付与
- 第2 Agent 用 OAuth consent 後、共通 Toolbox の `mcpconn.who_am_i` が delegated identity で成功
- model endpoint を path prefix 付き API Management gateway に変更後、version 2 が `active`
- gateway 経由の model-only 応答と共通 Toolbox の delegated `who_am_i` がともに成功

別 account と gateway の実 endpoint、deployment、resource ID、runtime principal は公開記録に含めません。

`UserEntraToken` 方式で発生した `Audience for incoming token is incorrect` は、この Custom OAuth 経路では発生せず、consent と委任ツール実行の両方が完了しました。

## トラブルシュート

- **初回にツールを取得できない**: connection が `OAuth2` か、consent 完了後の request に token が付くか確認します。`tools/list` も認証必須です。
- **401**: OAuth scope、Easy Auth audience、App B client allow-list、PRM scope を確認します。
- **403 required delegated scope missing**: Function に到達した token の `scp` が `access_as_user` か確認します。
- **consent loop**: `MCP_OAUTH_REDIRECT_URI` が OAuth client App の Web redirect URI にあるか確認します。
- **connection create は成功するが redirect がない**: ARM property は CLI version により `redirectUrl` または `oauthRedirectUrl` です。本 hook は両方に対応します。
- **Flex deployment storage 403**: UAMI RBAC、Function VNet integration、Storage private DNS/private endpoints を確認します。

## 削除

`azd down` は Bicep 管理の Azure resources を削除します。既存 Foundry project 内の connection、Toolbox、Hosted Agent、および Entra Apps は共有外部 resource のため自動削除しません。影響確認後に個別削除してください。

## 一次情報

- [MCP OAuth identity passthrough](https://learn.microsoft.com/azure/foundry/agents/how-to/mcp-authentication)
- [Foundry Toolbox](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox)
- [Hosted Agent source deployment](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent-code)
- [Azure Functions MCP bindings](https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp)
- [Azure Functions MCP tool trigger](https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp-tool-trigger)
