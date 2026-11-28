import json
from google_auth_oauthlib.flow import InstalledAppFlow

# Chạy file này 1 LẦN DUY NHẤT trên máy tính cá nhân để lấy YT_REFRESH_TOKEN
# Tải file client_secret.json từ Google Cloud Console (OAuth 2.0 Desktop App) đặt cùng thư mục này.

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

def main():
    flow = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
    creds = flow.run_local_server(port=0)
    print("\n=== COPY CÁC GIÁ TRỊ SAU VÀO GITHUB SECRETS ===")
    print("YT_CLIENT_ID     :", creds.client_id)
    print("YT_CLIENT_SECRET :", creds.client_secret)
    print("YT_REFRESH_TOKEN :", creds.refresh_token)

if __name__ == "__main__":
    main()
