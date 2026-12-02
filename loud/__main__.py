import sys

if "--restore-route" in sys.argv:
    from .helper import main
else:
    from .webapp import main

main()
