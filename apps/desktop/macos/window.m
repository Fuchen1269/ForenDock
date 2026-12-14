// Offline preview window. Only the user's selected path is sent to the local UI.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface DockWindow : NSObject <NSApplicationDelegate, WKNavigationDelegate, WKScriptMessageHandlerWithReply>
@property(strong) NSWindow *window;
@property(strong) NSURL *entry;
@end

@implementation DockWindow
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app {
    return YES;
}
- (BOOL)local:(NSURL *)url {
    return [url.scheme isEqual:@"http"] && [url.host isEqual:@"127.0.0.1"] &&
        [url.port isEqual:self.entry.port] && [url.path isEqual:@"/"];
}
- (void)webView:(WKWebView *)view decidePolicyForNavigationAction:(WKNavigationAction *)action
        decisionHandler:(void (^)(WKNavigationActionPolicy))handler {
    handler([self local:action.request.URL] ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}
- (void)userContentController:(WKUserContentController *)controller
      didReceiveScriptMessage:(WKScriptMessage *)message
                 replyHandler:(void (^)(id, NSString *))reply {
    if (!message.frameInfo.isMainFrame || ![self local:message.webView.URL]) {
        reply(nil, @"请使用本机工作台");
        return;
    }
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseFiles = YES;
    panel.canChooseDirectories = YES;
    panel.allowsMultipleSelection = NO;
    panel.resolvesAliases = NO;
    panel.prompt = @"选择检材";
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse result){
        reply(result == NSModalResponseOK ? panel.URL.path : @"", nil);
    }];
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    NSMenu *menu = [NSMenu new];
    NSMenuItem *application = [menu addItemWithTitle:@"证枢" action:nil keyEquivalent:@""];
    application.submenu = [[NSMenu alloc] initWithTitle:@"证枢"];
    [application.submenu addItemWithTitle:@"退出证枢" action:@selector(terminate:) keyEquivalent:@"q"];
    NSMenuItem *edit = [menu addItemWithTitle:@"编辑" action:nil keyEquivalent:@""];
    edit.submenu = [[NSMenu alloc] initWithTitle:@"编辑"];
    [edit.submenu addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];
    [edit.submenu addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [edit.submenu addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];
    [edit.submenu addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [edit.submenu addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    NSMenuItem *windowMenu = [menu addItemWithTitle:@"窗口" action:nil keyEquivalent:@""];
    windowMenu.submenu = [[NSMenu alloc] initWithTitle:@"窗口"];
    [windowMenu.submenu addItemWithTitle:@"关闭" action:@selector(performClose:) keyEquivalent:@"w"];
    NSApp.mainMenu = menu;
    NSRect frame = NSScreen.mainScreen.visibleFrame;
    NSRect size = NSMakeRect(0, 0, MIN(frame.size.width * 0.94, 1600), MIN(frame.size.height * 0.94, 1000));
    self.window = [[NSWindow alloc] initWithContentRect:size
        styleMask:(NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable|NSWindowStyleMaskResizable)
        backing:NSBackingStoreBuffered defer:NO];
    self.window.title = @"证枢 · ForenDock";
    self.window.minSize = NSMakeSize(940, 620);
    self.window.releasedWhenClosed = NO;
    WKWebViewConfiguration *cfg = [WKWebViewConfiguration new];
    cfg.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
    [cfg.userContentController addScriptMessageHandlerWithReply:self contentWorld:WKContentWorld.pageWorld name:@"chooseEvidence"];
    WKWebView *view = [[WKWebView alloc] initWithFrame:size configuration:cfg];
    view.navigationDelegate = self;
    self.window.contentView = view;
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [view loadRequest:[NSURLRequest requestWithURL:self.entry]];
    [NSApp activate];
}
@end

int main(void) {
    @autoreleasepool {
        char entry[256];
        if (!fgets(entry, sizeof(entry), stdin)) return 1;
        entry[strcspn(entry, "\r\n")] = 0;
        DockWindow *delegate = [DockWindow new];
        delegate.entry = [NSURL URLWithString:[NSString stringWithUTF8String:entry]];
        if (![delegate local:delegate.entry]) return 1;
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
