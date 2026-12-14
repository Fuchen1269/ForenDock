// Offline preview window. Only the user's selected path is sent to the local UI.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface DockWindow : NSObject <NSApplicationDelegate, WKNavigationDelegate, WKScriptMessageHandlerWithReply>
@property(strong) NSWindow *window;
@property(strong) NSURL *entry;
@property BOOL selfTest;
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
- (void)webView:(WKWebView *)view didFinishNavigation:(WKNavigation *)navigation {
    if (!self.selfTest || ![self local:view.URL]) return;
    // Only the isolated test supervisor enables this. Exercise the real WebKit JS runtime.
    NSString *test = @"const query=s=>document.querySelector(s);"
        "const wait=async s=>{for(let i=0;i<200;i++){if(query(s))return query(s);"
        "await new Promise(r=>setTimeout(r,100))}throw Error(s)};"
        "await wait('#page-projects .project-row');"
        "if (document.querySelectorAll('#rail .rail-btn').length!==7)throw Error('rail');"
        "if (!window.webkit.messageHandlers.chooseEvidence)throw Error('file chooser');"
        "query('[data-act=demo]').click();await wait('#page-bench .finding');"
        "query('#rail [data-id=process]').click();await wait('#page-process .stage.done');"
        "return document.querySelectorAll('#page-process .track').length;";
    [view callAsyncJavaScript:test arguments:@{} inFrame:nil inContentWorld:WKContentWorld.pageWorld
        completionHandler:^(id count, NSError *error){
            if (error || ![count isEqual:@7]) {
                fprintf(stderr, "WebKit smoke test failed (%ld)\n", (long)error.code);
                exit(1);
            }
            printf("WebKit · native window, local connection, demo, DAG and seven tracks OK\n");
            [NSApp terminate:nil];
        }];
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
    if (!self.selfTest) [self.window makeKeyAndOrderFront:nil];
    [view loadRequest:[NSURLRequest requestWithURL:self.entry]];
    if (!self.selfTest) [NSApp activate];
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        char entry[256];
        if (!fgets(entry, sizeof(entry), stdin)) return 1;
        entry[strcspn(entry, "\r\n")] = 0;
        __attribute__((objc_precise_lifetime)) DockWindow *delegate = [DockWindow new];
        delegate.selfTest = argc == 2 && !strcmp(argv[1], "--self-test");
        delegate.entry = [NSURL URLWithString:[NSString stringWithUTF8String:entry]];
        if (![delegate local:delegate.entry]) return 1;
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:delegate.selfTest ? NSApplicationActivationPolicyAccessory : NSApplicationActivationPolicyRegular];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
