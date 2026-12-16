path = "/run/user/1000/gvfs/smb-share:server=rapid200-nas0.local,share=rapid200-windows-share/test2.txt"
with open(path, 'r') as f:
    print(f.read())
