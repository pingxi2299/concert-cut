# App 的進入點（PyInstaller 用）
import multiprocessing

if __name__ == "__main__":
    # 打包後的 App 裡，multiprocessing 會用同一個執行檔啟動輔助程序（例如 resource_tracker）；
    # 一定要先呼叫這個，否則輔助程序會把整個 App 再打開一次（多出第二個視窗）
    multiprocessing.freeze_support()
    from concert_cut.app import main

    main()
