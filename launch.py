import sys

if "--restore-route" in sys.argv:
    from loud.helper import main
else:
    from loud.webapp import main

main()
