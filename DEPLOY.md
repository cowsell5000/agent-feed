# Agent Feed 部署包

狀態：部署包已備好並實測（2027-01-01），尚未上線、未收款、帳本 NT$0。

## 內容
- `app.py`：正式版伺服器（純 Python 標準庫，無需安裝套件）。付費端點經 x402 facilitator 真實驗證＋結算，驗證失敗絕不給資料。
- `render.yaml`：Render 免費方案部署設定，預設 testnet。
- `sample-events.json` / `agent-card.json` / `llms.txt`：資料與發現層。

## 上線步驟
1. **測試網先行**（不用註冊任何付費帳號）：把 deploy/ 資料夾推到 Render（免費帳號，GitHub 連結或手動上傳），環境變數已寫在 render.yaml：收款地址已填、X402_NETWORK=testnet。用測試網 USDC 走一遍付費流程確認。
2. **註冊 Coinbase Developer Platform**（使用者本人，免費）：portal.cdp.coinbase.com 建立 API key。
3. **切主網**：在 Render 設定 CDP_API_KEY_ID / CDP_API_KEY_SECRET（用平台的環境變數介面填，不要貼在聊天裡），X402_NETWORK 改 mainnet，重新部署。
4. **上架目錄**：到 x402scan.com/resources/register 提交公開網址；Coinbase Agentic.Market 在第一筆主網結算後自動收錄。

## 安全邊界
- 收款地址是公開資訊；私鑰／助記詞永遠不進程式、不用給 Muse。
- CDP API key 只填在部署平台的環境變數，不寫進檔案、不貼聊天。
- 資料為公開大戶持倉整理，附來源與延遲警告；不是投資建議或跟單訊號。
- 祈福層明寫象徵性儀式、不保證效果；打賞自願。
