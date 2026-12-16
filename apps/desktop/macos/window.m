// Offline preview window. Only the user's selected path is sent to the local UI.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#include <poll.h>

@interface DockWindow : NSObject <NSApplicationDelegate, WKNavigationDelegate, WKScriptMessageHandlerWithReply>
@property(strong) NSWindow *window;
@property(strong) NSURL *entry;
@property BOOL selfTest;
@property(strong) NSTask *session;
@property(strong) NSFileHandle *owner;
@property(strong) dispatch_semaphore_t finished;
@property BOOL shuttingDown;
@end

@implementation DockWindow
- (void)applicationWillTerminate:(NSNotification *)notification {
    [self stopSession];
}
- (void)stopSession {
    self.shuttingDown = YES;
    if (!self.session) return;
    [self.owner closeFile];
    if (self.session.running && dispatch_semaphore_wait(self.finished, dispatch_time(DISPATCH_TIME_NOW, 29 * NSEC_PER_SEC)))
        [self.session terminate];
    self.session = nil;
}
- (BOOL)startSession:(NSBundle *)bundle {
    NSString *python = [bundle objectForInfoDictionaryKey:@"FDInterpreter"];
    NSString *workspace = NSProcessInfo.processInfo.environment[@"FDOCK_WORKSPACE"] ?:
        [bundle objectForInfoDictionaryKey:@"FDWorkspace"];
    if (!python.isAbsolutePath || !workspace.isAbsolutePath) return NO;
    NSString *entry = [bundle.resourcePath stringByAppendingPathComponent:@"runtime/scripts/bundle_session.py"];
    NSPipe *control = [NSPipe pipe], *out = [NSPipe pipe];
    self.owner = control.fileHandleForWriting;
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:python];
    task.arguments = @[@"-I", @"-B", entry, workspace];
    task.currentDirectoryURL = bundle.resourceURL;
    task.standardInput = control;
    task.standardOutput = out;
    self.finished = dispatch_semaphore_create(0);
    __weak DockWindow *window = self;
    task.terminationHandler = ^(NSTask *finished) {
        DockWindow *active = window;
        if (!active) return;
        dispatch_semaphore_signal(active.finished);
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!active.shuttingDown && active.window) [NSApp terminate:nil];
        });
    };
    if (![task launchAndReturnError:nil]) return NO;
    self.session = task;
    struct pollfd ready = {out.fileHandleForReading.fileDescriptor, POLLIN, 0};
    if (poll(&ready, 1, 30000) <= 0 || !(ready.revents & POLLIN)) return NO;
    NSData *line = out.fileHandleForReading.availableData;
    if (line.length > 256) return NO;
    NSString *url = [[NSString alloc] initWithData:line encoding:NSUTF8StringEncoding];
    self.entry = [NSURL URLWithString:[url stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet]];
    return [self local:self.entry] && self.entry.fragment.length == 64;
}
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
        "const wait=async s=>{for(let end=Date.now()+20000;Date.now()<end;){if(query(s))return query(s);"
        "await new Promise(r=>setTimeout(r,100))}throw Error(s)};"
        "await wait('#page-projects .project-row');"
        "if (document.querySelectorAll('#rail .rail-btn').length!==7)throw Error('rail');"
        "if (!window.webkit.messageHandlers.chooseEvidence)throw Error('file chooser');"
        "query('[data-act=demo]').click();await wait('#page-bench .finding');"
        "(await wait('.tree-file[data-id$=\"/bands.wav\"]')).click();"
        "(await wait('[data-act=viewer-media]')).click();await wait('.media-clip > svg > path');"
        "(await wait('.media-side [data-act=media-close]')).click();"
        "(await wait('[data-act=viewer-mode][data-id=spectrum]')).click();"
        "const canvas=await wait('.wave-plot canvas');"
        "if(!canvas.width||!canvas.height||!canvas.getAttribute('aria-label')?.includes('1000 Hz'))"
        "throw Error('spectrum');"
        "const searchFile=s=>{const input=query('#file-search');input.value=s;"
        "input.dispatchEvent(new Event('input',{bubbles:true}))};searchFile('campus.raw');"
        "(await wait('.tree-scroll[data-scroll=\"tree-campus.raw\"] .tree-file[data-id$=\"/campus.raw\"]')).click();"
        "(await wait('[data-act=viewer-disk]')).click();"
        "(await wait('[data-form=disk-scan] button[type=submit]')).click();"
        "(await wait('.disk-list [data-act=disk-folder]')).click();await wait('.disk-route');"
        "const member=[...document.querySelectorAll('.disk-list [data-act=disk-inspect]')]"
        ".find(e=>e.textContent.includes('西区 2024 年度报表.csv'));"
        "if(!member)throw Error('logical image');member.click();await wait('.disk-choice .disk-loc');"
        "searchFile('');"
        "query('[data-act=work-tab][data-id=mobile]').click();"
        "await wait('.mobile-strip article');await wait('.mobile-message');"
        "query('[data-act=mobile-view][data-id=diff]').click();await wait('.mobile-weak');"
        "query('[data-act=mobile-view][data-id=history]').click();await wait('.mobile-history');"
        "const mobileReady='.mobile-pane[aria-busy=false] ';"
        "query('[data-act=mobile-view][data-id=template]').click();"
        "(await wait(mobileReady+'[data-submit=mobile-preview]')).click();"
        "if(!(await wait(mobileReady+'.mobile-preview')).textContent.includes('仅留存一条活动消息'))"
        "throw Error('mapping preview');"
        "query('[data-submit=mobile-save]').click();"
        "for(let end=Date.now()+20000;!query(mobileReady+'.mobile-map-job')?.textContent.includes('发布 1 条');){"
        "if(Date.now()>end)throw Error('mapping publication');await new Promise(r=>setTimeout(r,100))}"
        "query('[data-act=mobile-view][data-id=threads]').click();"
        "(await wait(mobileReady+'.thread-room-list [data-act=mobile-thread-room]')).click();"
        "if(!(await wait(mobileReady+'.thread-note.selected')).textContent.includes('仅留存一条活动消息'))"
        "throw Error('thread projection');await wait('.activity-fields .thread-coord');"
        "query('[data-act=mobile-view][data-id=ledger]').click();query('[data-act=mobile-benchmark]').click();"
        "const scores=await wait('.mobile-benchmark');"
        "if(scores.querySelectorAll('tbody tr').length!==5||!scores.textContent.includes('净增 +3'))throw Error('EX-14');"
        "query('#rail [data-id=process]').click();await wait('#page-process [data-act=job-mapping]');"
        "const jobButtons=[...document.querySelectorAll('#page-process [data-act=job-select]')];"
        "const mapped=jobButtons.find(e=>e.textContent.includes('模板重算'));"
        "if(!mapped)throw Error('mapping job');mapped.click();"
        "if(!query('#page-process .dag')?.textContent.includes('发布映射'))throw Error('mapping stages');"
        "const demo=[...document.querySelectorAll('#page-process [data-act=job-select]')]"
        ".find(e=>e.textContent.includes('演示案件'));if(!demo)throw Error('demo job');demo.click();"
        "await wait('#page-process .stage.done');"
        "if(document.querySelectorAll('#page-process .dag .stage.done').length!==4)throw Error('demo stages');"
        "return document.querySelectorAll('#page-process .track').length;";
    [view callAsyncJavaScript:test arguments:@{} inFrame:nil inContentWorld:WKContentWorld.pageWorld
        completionHandler:^(id count, NSError *error){
            if (error || ![count isEqual:@7]) {
                fprintf(stderr, "WebKit smoke test failed (%ld) %s\n", (long)error.code,
                        [error.userInfo[@"WKJavaScriptExceptionMessage"] UTF8String] ?: "unexpected result");
                exit(1);
            }
            printf("WebKit · native window, local connection, media clip, WAV spectrum, logical image, template jobs, conversation, mobile EX-14, DAG and seven tracks OK\n");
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
    if (@available(macOS 14, *)) {
        if (self.selfTest) cfg.preferences.inactiveSchedulingPolicy = WKInactiveSchedulingPolicyNone;
    }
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
        __attribute__((objc_precise_lifetime)) DockWindow *delegate = [DockWindow new];
        delegate.selfTest = argc == 2 && !strcmp(argv[1], "--self-test");
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:delegate.selfTest ? NSApplicationActivationPolicyAccessory : NSApplicationActivationPolicyRegular];
        NSBundle *bundle = NSBundle.mainBundle;
        if ([bundle.bundleIdentifier isEqual:@"local.forendock.desktop"]) {
            if (![delegate startSession:bundle]) {
                [delegate stopSession];
                fprintf(stderr, "ForenDock: unable to start local workspace\n");
                if (!delegate.selfTest) {
                    NSAlert *alert = [NSAlert new];
                    alert.messageText = @"证枢无法启动本地工作区";
                    alert.informativeText = @"请检查该工作区是否已被占用。若更换了 Python 解释器或移动了仓库，请在仓库运行 scripts/package_desktop.sh 重新打包。";
                    [alert runModal];
                }
                return 1;
            }
        } else {
            char entry[256];
            if (!fgets(entry, sizeof(entry), stdin)) return 1;
            entry[strcspn(entry, "\r\n")] = 0;
            delegate.entry = [NSURL URLWithString:[NSString stringWithUTF8String:entry]];
            if (![delegate local:delegate.entry]) return 1;
        }
        app.delegate = delegate;
        [app run];
        [delegate stopSession];
    }
    return 0;
}
