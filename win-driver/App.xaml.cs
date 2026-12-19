using System.Drawing;
using System.Threading;
using System.Windows;
using System.Windows.Forms;
using WinSkydive.WinDriver.Core;
using WinSkydive.WinDriver.UI;

namespace WinSkydive.WinDriver;

public partial class App : System.Windows.Application
{
    private Mutex? _singleInstance;
    private WsServer? _wsServer;
    private UiaWorker? _uiaWorker;
    private DxgiCapture? _dxgiCapture;
    private OcrWorker? _ocrWorker;
    private InputHooks? _inputHooks;
    private PillWindow? _pillWindow;
    private OverlayWindow? _overlayWindow;
    private NotifyIcon? _trayIcon;

    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        bool headless = e.Args.Any(a => string.Equals(a, "--headless", StringComparison.OrdinalIgnoreCase));

        _singleInstance = new Mutex(true, "Local\\WinSkydive.WinDriver.Singleton", out bool createdNew);
        if (!createdNew)
        {
            Console.Error.WriteLine("[WinDriver] Another instance is already running.");
            Shutdown(1);
            return;
        }

        Console.CancelKeyPress += (_, args) =>
        {
            args.Cancel = true;
            Dispatcher.InvokeShutdown();
        };

        try
        {
            var indexer = new AppIndexer();
            await indexer.InitializeAsync().ConfigureAwait(true);

            var windows = new WindowManager();
            var launcher = new ShellLauncher(indexer, windows);
            _uiaWorker = new UiaWorker(windows);
            _dxgiCapture = new DxgiCapture(windows);
            _ocrWorker = new OcrWorker(windows, _dxgiCapture);
            _inputHooks = new InputHooks();
            _inputHooks.InstallHooks();

            if (!headless)
            {
                _overlayWindow = new OverlayWindow();
                _overlayWindow.Show();

                _pillWindow = new PillWindow();
                _pillWindow.Show();

                InitTrayIcon();
            }

            _wsServer = new WsServer(
                indexer,
                windows,
                launcher,
                _uiaWorker,
                _dxgiCapture,
                _ocrWorker,
                _inputHooks,
                _pillWindow,
                _overlayWindow);

            _dxgiCapture.FrameReady += frame =>
                _ = _wsServer.BroadcastEventAsync("screen.frame", frame);

            DriverLogger.LogEmitted += (level, ev, payload) =>
                _ = _wsServer.BroadcastEventAsync("driver.log", new { level, event_name = ev, payload });

            _inputHooks.UserInterrupted += reason =>
                _ = _wsServer.BroadcastEventAsync("user.interrupt", new { reason });
            _inputHooks.UserAborted += source =>
                _ = _wsServer.BroadcastEventAsync("user.abort", new { source });

            if (_pillWindow is not null)
            {
                _pillWindow.CommandSubmitted += text =>
                    _ = _wsServer.BroadcastEventAsync("ui.command", new { text });
                _pillWindow.ReviewDecided += (reviewId, approved) =>
                    _ = _wsServer.BroadcastEventAsync("ui.review_decision", new { review_id = reviewId, approved });
                _pillWindow.AbortRequested += source =>
                    _ = _wsServer.BroadcastEventAsync("user.abort", new { source });
                _pillWindow.VoiceToggleRequested += source =>
                    _ = _wsServer.BroadcastEventAsync("ui.voice_toggle", new { source });
                _pillWindow.SettingsChanged += (voiceMode, showReticles, echoGate) =>
                    _ = _wsServer.BroadcastEventAsync("ui.settings_changed", new
                    {
                        voice_mode = voiceMode,
                        show_reticles = showReticles,
                        echo_gate = echoGate,
                    });
                _pillWindow.QuitRequested += () => _ = InitiateUserQuitAsync();
                _pillWindow.ReindexRequested += async () =>
                {
                    int count = await indexer.ReindexAsync().ConfigureAwait(false);
                    _pillWindow.NotifyAppsReindexed(count);
                };
                _pillWindow.OpenLogsRequested += OpenLogsFolder;
                _pillWindow.ButtonClicked += btnId =>
                {
                    DriverLogger.Info("ui.button_click", $"Clicked '{btnId}'", new { button = btnId });
                    _ = _wsServer.BroadcastEventAsync("ui.button_click", new { button = btnId });
                };
            }

            _wsServer.Start();

            Console.WriteLine(
                $"[WinDriver] Ready | headless={headless} | elevated={ShellLauncher.IsElevated()} | dpi=PerMonitorV2 | indexed_apps={indexer.Count}");
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[WinDriver] Startup failed: {ex}");
            Shutdown(2);
        }
    }

    private void InitTrayIcon()
    {
        var menu = new ContextMenuStrip();
        menu.Items.Add("Show / Hide Pill", null, (_, _) => Dispatcher.Invoke(() =>
        {
            if (_pillWindow is null) return;
            if (_pillWindow.IsVisible) _pillWindow.Hide();
            else { _pillWindow.Show(); _pillWindow.ToggleExpand(); }
        }));
        menu.Items.Add("Toggle Voice", null, (_, _) =>
        {
            if (_wsServer is not null)
                _ = _wsServer.BroadcastEventAsync("ui.voice_toggle", new { source = "tray" });
        });
        menu.Items.Add("Open Debug Logs", null, (_, _) => OpenLogsFolder());
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Exit WinSkydive", null, (_, _) => _ = InitiateUserQuitAsync());

        _trayIcon = new NotifyIcon
        {
            Icon = SystemIcons.Application,
            Text = "WinSkydive",
            ContextMenuStrip = menu,
            Visible = true,
        };
        _trayIcon.DoubleClick += (_, _) => Dispatcher.Invoke(() => _pillWindow?.ToggleExpand());
    }

    private static void OpenLogsFolder()
    {
        try
        {
            System.IO.Directory.CreateDirectory(DriverLogger.LogsDirectory);
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo
            {
                FileName = DriverLogger.LogsDirectory,
                UseShellExecute = true,
            });
        }
        catch (Exception ex)
        {
            DriverLogger.Error("ui.open_logs_failed", ex.Message);
        }
    }

    private async Task InitiateUserQuitAsync()
    {
        if (_wsServer is not null)
        {
            try
            {
                await _wsServer.BroadcastEventAsync("driver.shutdown", new { reason = "user_quit" }).ConfigureAwait(false);
                await Task.Delay(120).ConfigureAwait(false);
            }
            catch { }
        }
        Dispatcher.InvokeShutdown();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        if (_trayIcon is not null)
        {
            _trayIcon.Visible = false;
            _trayIcon.Dispose();
            _trayIcon = null;
        }
        _wsServer?.Dispose();
        _inputHooks?.Dispose();
        _dxgiCapture?.Dispose();
        _uiaWorker?.Dispose();
        _overlayWindow?.Close();
        _pillWindow?.Close();
        _singleInstance?.ReleaseMutex();
        _singleInstance?.Dispose();
        base.OnExit(e);
    }
}
