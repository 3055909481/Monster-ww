if __name__ == '__main__':
    import sys

    if len(sys.argv) >= 2 and sys.argv[1] == '--map-overlay':
        from src.mapoverlay.app import main as map_overlay_main
        sys.exit(map_overlay_main(sys.argv[2:]))

    from src.bootstrap import bootstrap

    OK, config = bootstrap(gui_type='qt')
    ok = OK(config)
    ok.start()
