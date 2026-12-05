if __name__ == '__main__':
    from src.bootstrap import bootstrap

    OK, config = bootstrap(gui_type='qt')
    config['debug'] = True
    # config['click_screenshots_folder'] = "click_screenshots"  # debug用 点击后截图文件夹
    ok = OK(config)
    ok.start()
