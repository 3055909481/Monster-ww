if __name__ == '__main__':
    from src.bootstrap import bootstrap

    OK, config = bootstrap(gui_type='qt')
    ok = OK(config)
    ok.start()
