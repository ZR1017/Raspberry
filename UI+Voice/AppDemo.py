import wx


class MyFrame(wx.Frame):
    def __init__(self, click1, click2,
                 *args, **kw):
        super(MyFrame, self).__init__(*args, **kw)

        # 创建面板
        panel = wx.Panel(self)

        # 创建静态文本
        self.label = wx.StaticText(panel, label="请点击按键开始交互")

        font = wx.Font(15, wx.DEFAULT, wx.NORMAL, wx.BOLD)
        self.label.SetFont(font)
        self.label.SetForegroundColour(wx.Colour(128, 0, 128))

        # 创建两个按钮
        self.button1 = wx.Button(panel, label="开始说话")
        self.button2 = wx.Button(panel, label="结束说话")

        # 绑定按钮事件
        self.button1.Bind(wx.EVT_BUTTON, click1)
        self.button2.Bind(wx.EVT_BUTTON, click2)

        # 使用BoxSizer管理布局
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        # 创建一个水平居中的BoxSizer用于静态文本
        label_sizer = wx.BoxSizer(wx.HORIZONTAL)
        label_sizer.AddStretchSpacer()
        label_sizer.Add(self.label, 0, wx.CENTER)
        label_sizer.AddStretchSpacer()

        # 水平排列两个按钮
        button_sizer = wx.BoxSizer(wx.HORIZONTAL)
        button_sizer.Add(self.button1, 0, wx.ALL, 5)
        button_sizer.Add(self.button2, 0, wx.ALL, 5)

        # 将静态文本和按钮加入主布局
        main_sizer.AddStretchSpacer()
        main_sizer.Add(label_sizer, 0, wx.EXPAND)
        main_sizer.Add(button_sizer, 0, wx.CENTER)
        main_sizer.AddStretchSpacer()

        panel.SetSizer(main_sizer)

        self.SetTitle("VoiceChat")
        self.SetSize((400, 200))

    def update_text(self, text):
        self.label.SetLabel(text)


class MyApp(wx.App):
    def OnInit(self):
        global frame
        return True

    def setButtonClicks(self, click1, click2):
        global frame
        frame = MyFrame(click1, click2, None)
        frame.Show(True)

    def update_text(self, text):
        frame.update_text(text)