' TV'sWEB: URL do servidor -> pareamento -> mosaico ao vivo (ou MediaWeb, em breve),
' com heartbeat. O botão * abre a tela de status/configuração sobre o vídeo.
' Esta é a render thread: aqui só estado, timers e tela. Toda chamada HTTP
' vai para um ApiTask (ver apiRequest) e volta em onApiResponse.
'
' Latência: o perfil vem da configuração da TV ("baixa" ou "normal"). No "baixa",
' mais de RebufferMax() travadas em RebufferWindowSeconds() ligam o fallback: o
' app pede o "normal" (/me/stream?perfil=normal) e avisa o servidor no heartbeat
' (estado "fallback_latencia") até a próxima troca de configuração.
'
' MediaWeb (modo "mediaweb"; "propaganda" é o nome antigo): um item por vez em tela
' cheia. A playlist nova é baixada (imagens para cachefs:) e só entra na troca de item,
' sem tela preta; a versão em uso vai no heartbeat (playlist_version) para o painel.
' Sem servidor, segue com a última playlist guardada no registry (mw_playlist).
'
' Registry (seção "exemplo"): server_url, token e mw_playlist.
' m.gen sobe a cada recomeço (troca de URL, 401...): respostas de requisições
' feitas antes disso são ignoradas.

sub init()
    print "[tvsweb] init"
    m.reg = CreateObject("roRegistrySection", "exemplo")
    m.device = CreateObject("roDeviceInfo")
    m.appVersion = CreateObject("roAppInfo").GetVersion()
    m.gen = 0
    m.tasks = []
    m.busy = {}
    m.config = invalid
    m.pairId = ""
    m.lastHeartbeat = ""
    m.retryAction = ""

    m.pairing = m.top.findNode("pairing")
    m.status = m.top.findNode("status")
    m.offline = m.top.findNode("offline")
    m.code = m.top.findNode("code")
    m.pairSub = m.top.findNode("pairSub")
    m.tvName = m.top.findNode("tvName")
    m.info = m.top.findNode("info")
    m.footer = m.top.findNode("footer")
    m.tiles = [m.top.findNode("tile0"), m.top.findNode("tile1"), m.top.findNode("tile2"), m.top.findNode("tile3")]
    m.top.findNode("version").text = "v" + m.appVersion

    m.video = m.top.findNode("video")
    m.video.observeField("state", "onVideoState")
    m.message = m.top.findNode("message")
    m.messageText = m.top.findNode("messageText")
    m.messageSub = m.top.findNode("messageSub")
    m.osd = m.top.findNode("osd")
    m.osdName = m.top.findNode("osdName")
    m.osdInfo = m.top.findNode("osdInfo")
    m.reconnect = m.top.findNode("reconnect")
    m.clock = CreateObject("roTimespan")
    m.stream = invalid
    m.view = ""
    m.statusOpen = false
    m.showingVideo = false
    m.showingMessage = false
    m.reconnectAttempt = 0
    m.reconnectPending = false
    m.bufferingSince = 0
    m.fallback = false          ' desistiu do perfil "baixa" nesta configuração
    m.fallbackVersion = -1
    m.rebuffers = []            ' instantes (m.clock) das travadas no perfil "baixa"
    m.wasPlaying = false        ' travada só conta depois que o vídeo tocou
    m.seekingUntil = 0          ' o pulo para o ao vivo também passa por buffering: não conta
    m.okDown = false
    m.okHoldFired = false
    m.now = CreateObject("roDateTime")
    m.clockOverlay = m.top.findNode("clockOverlay")
    m.clockText = m.top.findNode("clockText")
    ' MediaWeb
    m.mediaweb = m.top.findNode("mediaweb")
    m.mwPosters = { A: m.top.findNode("mwA"), B: m.top.findNode("mwB") }
    m.mwPosters.A.observeField("loadStatus", "onMwPosterLoad")
    m.mwPosters.B.observeField("loadStatus", "onMwPosterLoad")
    m.mwVideo = m.top.findNode("mwVideo")
    m.mwVideo.observeField("state", "onMwVideoState")
    m.mwFade = m.top.findNode("mwFade")
    m.mwFadeIn = m.top.findNode("mwFadeIn")
    m.mwFadeOut = m.top.findNode("mwFadeOut")
    m.mwTimer = m.top.findNode("mwTimer")
    m.mwTimer.observeField("fire", "onMwTimer")
    m.mwRetryTimer = m.top.findNode("mwRetryTimer")
    m.mwRetryTimer.observeField("fire", "onMwRetryTimer")
    m.mwItens = invalid         ' playlist na tela
    m.mwVersion = -1            ' playlist_version na tela (vai no heartbeat)
    m.mwPendente = invalid      ' playlist nova já baixada, entra na próxima troca de item
    m.mwBaixando = false
    m.mwBaixandoVersion = -1
    m.mwGen = 0
    m.estadoExtra = invalid     ' ex.: "erro_video:12", vai uma vez no heartbeat
    m.mwIdx = -1
    m.mwItemId = invalid
    m.mwTopo = ""               ' "A" ou "B": a imagem que está aparecendo
    m.mwAguardando = ""         ' poster carregando a próxima imagem
    m.showingMediaweb = false

    m.reconnectTimer = m.top.findNode("reconnectTimer")
    m.reconnectTimer.observeField("fire", "onReconnectTimer")
    m.watchTimer = m.top.findNode("watchTimer")
    m.watchTimer.duration = WatchSeconds()
    m.watchTimer.observeField("fire", "onWatchTimer")
    m.osdTimer = m.top.findNode("osdTimer")
    m.osdTimer.observeField("fire", "onOsdTimer")
    m.okHoldTimer = m.top.findNode("okHoldTimer")
    m.okHoldTimer.duration = OkHoldSeconds()
    m.okHoldTimer.observeField("fire", "onOkHoldTimer")
    m.clockTimer = m.top.findNode("clockTimer")
    m.clockTimer.observeField("fire", "onClockTimer")

    m.pollTimer = m.top.findNode("pollTimer")
    m.pollTimer.duration = PairPollSeconds()
    m.pollTimer.observeField("fire", "onPollTimer")
    m.heartbeatTimer = m.top.findNode("heartbeatTimer")
    m.heartbeatTimer.duration = HeartbeatSeconds()
    m.heartbeatTimer.observeField("fire", "onHeartbeatTimer")
    m.retryTimer = m.top.findNode("retryTimer")
    m.retryTimer.duration = RetrySeconds()
    m.retryTimer.observeField("fire", "onRetryTimer")

    m.top.setFocus(true)
    m.serverUrl = regRead("server_url")
    migrated = MigrateServerUrl(m.serverUrl)
    if migrated <> m.serverUrl
        ' app antigo (módulo de TVs dentro do DVRweb): mesmo servidor, caminho novo; o token continua valendo
        print "[tvsweb] URL antiga "; m.serverUrl; " trocada por "; migrated
        regWrite("server_url", migrated)
        m.serverUrl = migrated
    end if
    if m.serverUrl = ""
        print "[tvsweb] primeira execução: sem URL do servidor"
        showUrlDialog()
    else
        start()
    end if
end sub

' ---------------------------------------------------------------- fluxo

sub start()
    m.gen = m.gen + 1
    stopTimers()
    hideOffline()
    m.token = regRead("token")
    print "[tvsweb] start gen="; m.gen; " servidor="; m.serverUrl; " token salvo="; (m.token <> "")
    if m.token = ""
        showPairing()
    else
        enterMain()
    end if
end sub

sub stopTimers()
    m.pollTimer.control = "stop"
    m.heartbeatTimer.control = "stop"
    m.retryTimer.control = "stop"
    m.osdTimer.control = "stop"
    m.osd.visible = false
    m.busy = {}
    m.heartbeatRunning = false
    stopVideo()
    stopMediaweb()
    hideMessage()
    m.stream = invalid
end sub

' algo falhou sem ser 401: aviso na tela e nova tentativa em RetrySeconds()
sub retryLater(action as String, res as Object)
    print "[tvsweb] falha em "; action; " (http "; res.code; " "; res.error; "), nova tentativa em "; RetrySeconds(); "s"
    m.offline.visible = true
    m.retryAction = action
    m.retryTimer.control = "start"
end sub

sub hideOffline()
    m.offline.visible = false
end sub

sub onRetryTimer()
    print "[tvsweb] tentando de novo: "; m.retryAction
    if m.retryAction = "pairStart"
        pairStart()
    else if m.retryAction = "pairPoll"
        m.pollTimer.control = "start"
    else if m.retryAction = "config"
        loadConfig()
    else if m.retryAction = "heartbeat"
        sendHeartbeat()
    end if
end sub

' token revogado, TV excluída ou desativada: volta para o pareamento
sub unauthorized()
    print "[tvsweb] 401: token não vale mais, voltando ao pareamento"
    regDelete("token")
    m.config = invalid
    m.stream = invalid
    start()
end sub

' ---------------------------------------------------------------- pareamento

sub showPairing()
    print "[tvsweb] tela de pareamento"
    m.view = "pairing"
    m.statusOpen = false
    m.status.visible = false
    m.pairing.visible = true
    m.code.text = "- - - - - -"
    m.pairSub.text = "Servidor: " + m.serverUrl + "     |     botão * troca o servidor"
    pairStart()
end sub

sub pairStart()
    m.pollTimer.control = "stop"
    body = {
        device_id: m.device.GetChannelClientId(),
        modelo: m.device.GetModel(),
        serial: m.device.GetModelDisplayName()
    }
    print "[tvsweb] pedindo código de pareamento"
    apiRequest("pairStart", "POST", ApiBase() + "/pair/start", body, false)
end sub

sub onPairStart(res as Object)
    if res.code <> 201 or res.body = invalid
        retryLater("pairStart", res)
        return
    end if
    hideOffline()
    m.pairId = res.body.pair_id
    m.code.text = spaced(res.body.codigo)
    print "[tvsweb] código "; res.body.codigo; " (expira em "; res.body.expira_em; ")"
    m.pollTimer.control = "start"
end sub

sub onPollTimer()
    if m.busy.poll = true then return
    m.busy.poll = true
    apiRequest("pairStatus", "GET", ApiBase() + "/pair/status?pair_id=" + m.pairId, invalid, false)
end sub

sub onPairStatus(res as Object)
    m.busy.poll = false
    if res.code <> 200 or res.body = invalid
        m.pollTimer.control = "stop"
        retryLater("pairPoll", res)
        return
    end if
    hideOffline()
    status = res.body.status
    if status = "pareado" and isNonEmptyString(res.body.token)
        print "[tvsweb] pareado: token recebido"
        m.pollTimer.control = "stop"
        regWrite("token", res.body.token)
        start()
    else if status = "pareado" or status = "expirado"
        ' "pareado" sem token = o token já foi entregue antes (não temos mais como lê-lo)
        print "[tvsweb] código "; status; ", gerando outro"
        pairStart()
    end if
end sub

' ---------------------------------------------------------------- status

sub enterMain()
    print "[tvsweb] TV pareada: carregando configuração"
    m.view = "main"
    m.statusOpen = false
    m.pairing.visible = false
    m.status.visible = false
    m.tvName.text = "Carregando configuração..."
    m.info.text = ""
    for each tile in m.tiles
        tile.text = ""
    end for
    updateFooter()
    loadConfig()
end sub

' botão *: status/configuração por cima do vídeo (Back volta)
sub openStatus()
    print "[tvsweb] tela de status aberta"
    m.statusOpen = true
    m.osd.visible = false
    m.video.visible = false
    m.mediaweb.visible = false
    m.message.visible = false
    m.status.visible = true
    updateFooter()
end sub

sub closeStatus()
    print "[tvsweb] tela de status fechada"
    m.statusOpen = false
    m.status.visible = false
    m.video.visible = m.showingVideo
    m.mediaweb.visible = m.showingMediaweb
    m.message.visible = m.showingMessage
end sub

sub loadConfig()
    print "[tvsweb] buscando /me/config"
    apiRequest("config", "GET", ApiBase() + "/me/config", invalid, true)
end sub

sub onConfig(res as Object)
    if res.code = 401
        unauthorized()
        return
    end if
    if res.code <> 200 or res.body = invalid
        ' sem servidor ao ligar: a MediaWeb segue com a última playlist guardada
        if m.mwItens = invalid then tryCachedMediaweb()
        retryLater("config", res)
        return
    end if
    hideOffline()
    m.config = res.body
    print "[tvsweb] config versão "; m.config.config_version; ": "; m.config.nome; " loja "; m.config.loja; " modo "; m.config.modo; " latência "; configPerfil()
    if m.fallback and m.config.config_version <> m.fallbackVersion
        print "[tvsweb] configuração nova: fim do fallback, volta para a latência "; configPerfil()
        m.fallback = false
        m.rebuffers = []
    end if
    renderStatus()
    if not m.heartbeatRunning
        m.heartbeatRunning = true
        sendHeartbeat()
        m.heartbeatTimer.control = "start"
    end if
    applyMode()
end sub

sub applyMode()
    if isMediaweb(m.config.modo)
        stopVideo()
        m.stream = invalid
        startMediaweb()
    else
        stopMediaweb()
        requestStream()
    end if
end sub

function isMediaweb(modo as Dynamic) as Boolean
    return modo = "mediaweb" or modo = "propaganda"
end function

sub renderStatus()
    c = m.config
    nl = Chr(10)
    modo = "Mosaico"
    if isMediaweb(c.modo)
        modo = "MediaWeb"
        if m.mwItens <> invalid then modo = modo + " (v" + m.mwVersion.ToStr() + ", " + m.mwItens.Count().ToStr() + " arquivo(s))"
    end if
    m.tvName.text = c.nome
    efetiva = "—"
    if m.stream <> invalid then efetiva = m.stream.qualidade_efetiva
    latencia = configPerfil() + " (no ar: " + playingPerfil() + ")"
    if m.fallback then latencia = latencia + " – travou demais, usando normal"
    m.info.text = "Loja " + c.loja + nl + "Modo: " + modo + nl + "Qualidade: " + c.qualidade_mosaico + " (no ar: " + efetiva + ")" + nl + "Latência: " + latencia + nl + "Versão da configuração: " + c.config_version.ToStr()
    for i = 0 to 3
        text = "Vazia"
        for each t in c.mosaico.tiles
            if t.posicao = i then text = t.dvr_nome + nl + "Canal " + t.canal.ToStr()
        end for
        m.tiles[i].text = text
        print "[tvsweb]   posição "; i + 1; ": "; text.Replace(nl, " / ")
    end for
    updateFooter()
end sub

sub updateFooter()
    hb = m.lastHeartbeat
    if hb = "" then hb = "ainda não enviado"
    m.footer.text = "IP " + localIp() + "     |     Último heartbeat: " + hb + "     |     Servidor: " + m.serverUrl + "     |     * troca o servidor     |     Back volta ao vídeo"
end sub

sub onHeartbeatTimer()
    sendHeartbeat()
end sub

sub sendHeartbeat()
    if m.busy.heartbeat = true then return
    m.busy.heartbeat = true
    estado = "carregando"
    if m.showingMediaweb and m.estadoExtra <> invalid
        estado = m.estadoExtra
        m.estadoExtra = invalid
    else if m.showingMediaweb
        estado = "mediaweb"
    else if m.fallback
        estado = "fallback_latencia"
    else if m.showingVideo
        estado = "mosaico:" + m.video.state
    else if m.showingMessage
        estado = "mensagem"
    end if
    body = { ip_local: localIp(), app_version: m.appVersion, estado: estado, resolucao: uiResolution() }
    if m.mwVersion >= 0 then body.playlist_version = m.mwVersion
    if m.showingMediaweb and m.mwItemId <> invalid then body.tocando_agora = m.mwItemId
    apiRequest("heartbeat", "POST", ApiBase() + "/me/heartbeat", body, true)
end sub

sub onHeartbeat(res as Object)
    m.busy.heartbeat = false
    if res.code = 401
        unauthorized()
        return
    end if
    if res.code <> 200 or res.body = invalid
        ' pausa o ciclo de 30 s e tenta de novo em 10 s; volta ao normal quando responder
        m.heartbeatTimer.control = "stop"
        retryLater("heartbeat", res)
        return
    end if
    hideOffline()
    m.heartbeatTimer.control = "start"
    m.lastHeartbeat = nowText()
    print "[tvsweb] heartbeat ok, config_version "; res.body.config_version
    updateFooter()
    if m.config = invalid or res.body.config_version <> m.config.config_version
        print "[tvsweb] configuração mudou, recarregando"
        loadConfig()
    else if isMediaweb(m.config.modo) and res.body.playlist_version <> invalid and res.body.playlist_version <> m.mwVersion and not m.mwBaixando
        print "[tvsweb] mediaweb: playlist nova no servidor (v"; res.body.playlist_version; "), buscando"
        loadConfig()
    end if
end sub

' ---------------------------------------------------------------- controle remoto

function onKeyEvent(key as String, press as Boolean) as Boolean
    if m.top.dialog <> invalid then return false
    ' OK: toque curto mostra quem é a TV; segurar OkHoldSeconds() liga/desliga o relógio
    if key = "OK" and m.view = "main" and not m.statusOpen and m.config <> invalid
        if press
            if not m.okDown   ' repetição do controle com o botão ainda apertado: ignora
                m.okDown = true
                m.okHoldFired = false
                m.okHoldTimer.control = "start"
            end if
        else
            m.okDown = false
            m.okHoldTimer.control = "stop"
            if not m.okHoldFired then showOsd()
        end if
        return true
    end if
    if not press then return false
    if key = "options"
        if m.view = "main" and not m.statusOpen
            openStatus()
        else
            print "[tvsweb] botão *: trocar servidor"
            showUrlDialog()
        end if
        return true
    end if
    if key = "back" and m.statusOpen
        closeStatus()
        return true
    end if
    return false
end function

sub onOkHoldTimer()
    m.okHoldFired = true
    m.osd.visible = false
    if m.clockOverlay.visible
        print "[tvsweb] relógio de medição desligado"
        m.clockTimer.control = "stop"
        m.clockOverlay.visible = false
    else
        print "[tvsweb] relógio de medição ligado"
        onClockTimer()
        m.clockOverlay.visible = true
        m.clockTimer.control = "start"
    end if
end sub

' hora:minuto:segundo.milissegundo do relógio da TV (a Roku acerta o relógio por NTP)
sub onClockTimer()
    m.now.Mark()
    m.now.ToLocalTime()
    ms = m.now.GetMilliseconds().ToStr()
    while Len(ms) < 3
        ms = "0" + ms
    end while
    m.clockText.text = pad2(m.now.GetHours()) + ":" + pad2(m.now.GetMinutes()) + ":" + pad2(m.now.GetSeconds()) + "." + ms
end sub

sub showOsd()
    efetiva = "—"
    if m.stream <> invalid then efetiva = m.stream.qualidade_efetiva
    m.osdName.text = m.config.nome
    latencia = playingPerfil()
    if m.fallback then latencia = latencia + " (fallback)"
    m.osdInfo.text = "Loja " + m.config.loja + "   ·   Qualidade: " + efetiva + "   ·   Latência: " + latencia + Chr(10) + "IP " + localIp() + "   ·   v" + m.appVersion
    m.osd.visible = true
    m.osdTimer.control = "start"
end sub

sub onOsdTimer()
    m.osd.visible = false
end sub

' ---------------------------------------------------------------- mosaico (vídeo)

sub requestStream()
    path = ApiBase() + "/me/stream"
    if m.fallback then path = path + "?perfil=normal"
    print "[tvsweb] pedindo "; path
    apiRequest("stream", "GET", path, invalid, true)
end sub

' perfil configurado no painel (servidor antigo sem o campo: normal)
function configPerfil() as String
    if m.config <> invalid and isNonEmptyString(m.config.perfil_latencia) then return m.config.perfil_latencia
    return "normal"
end function

' perfil do que está tocando agora (o servidor confirma em perfil_efetivo)
function playingPerfil() as String
    if m.stream <> invalid and isNonEmptyString(m.stream.perfil_efetivo) then return m.stream.perfil_efetivo
    if m.fallback then return "normal"
    return configPerfil()
end function

' travada no perfil "baixa": mais de RebufferMax() na janela liga o fallback
sub registerRebuffer(reason as String)
    if m.fallback or playingPerfil() <> "baixa" then return
    now = m.clock.TotalSeconds()
    kept = []
    for each t in m.rebuffers
        if now - t <= RebufferWindowSeconds() then kept.Push(t)
    end for
    kept.Push(now)
    m.rebuffers = kept
    print "[tvsweb] travada no perfil baixa ("; reason; "): "; kept.Count(); " em "; RebufferWindowSeconds(); " s"
    if kept.Count() > RebufferMax() then enterFallback()
end sub

sub enterFallback()
    print "[tvsweb] latência baixa travando demais: passando para a normal até a próxima configuração"
    m.fallback = true
    m.fallbackVersion = m.config.config_version
    m.rebuffers = []
    m.busy.heartbeat = false   ' avisa o servidor já, sem esperar o ciclo de 60 s
    sendHeartbeat()
    requestStream()
end sub

sub onStream(res as Object)
    if res.code = 401
        unauthorized()
        return
    end if
    if res.code = 409 and res.body <> invalid
        ' nada para tocar (mosaico vazio): espera o painel mudar a configuração
        print "[tvsweb] sem vídeo: "; res.body.detail
        stopVideo()
        m.stream = invalid
        showMessage(res.body.detail, "A tela atualiza sozinha quando o mosaico for configurado no painel.")
        return
    end if
    if res.code <> 200 or res.body = invalid
        reason = "http " + res.code.ToStr()
        if res.body <> invalid and res.body.detail <> invalid then reason = reason + ": " + res.body.detail
        scheduleReconnect("/me/stream falhou (" + reason + ")")
        return
    end if
    hideMessage()
    same = m.stream <> invalid and m.stream.sid = res.body.sid and m.video.state = "playing"
    m.stream = res.body
    renderStatus()
    if same
        print "[tvsweb] mesma sessão "; res.body.sid; ", vídeo segue"
        return
    end if
    playStream(absoluteUrl(res.body.url))
end sub

sub playStream(url as String)
    print "[tvsweb] tocando "; url; " ("; m.stream.qualidade_efetiva; ")"
    content = CreateObject("roSGNode", "ContentNode")
    content.url = url
    content.streamFormat = "hls"
    content.live = true
    m.video.content = content
    m.showingVideo = true
    m.video.visible = not m.statusOpen
    m.bufferingSince = 0
    m.wasPlaying = false
    m.video.control = "play"
    m.watchTimer.control = "start"
end sub

sub stopVideo()
    m.watchTimer.control = "stop"
    m.reconnectTimer.control = "stop"
    m.reconnectPending = false
    m.reconnect.visible = false
    m.showingVideo = false
    m.video.visible = false
    m.video.control = "stop"
end sub

sub onVideoState()
    state = m.video.state
    print "[tvsweb] player: "; state
    if state = "playing"
        m.reconnect.visible = false
        m.reconnectAttempt = 0
        m.bufferingSince = 0
        m.wasPlaying = true
    else if state = "buffering"
        if m.bufferingSince = 0 then m.bufferingSince = m.clock.TotalSeconds()
        if m.wasPlaying and m.clock.TotalSeconds() >= m.seekingUntil then registerRebuffer("buffering")
    else if state = "error"
        if m.wasPlaying then registerRebuffer("erro do player")
        scheduleReconnect("erro do player " + m.video.errorCode.ToStr() + ": " + m.video.errorMsg)
    else if state = "finished"
        scheduleReconnect("o vídeo terminou")
    end if
end sub

' a cada WatchSeconds(): buffering travado e atraso em relação ao ao vivo
sub onWatchTimer()
    state = m.video.state
    if state = "buffering" and m.bufferingSince > 0 and m.clock.TotalSeconds() - m.bufferingSince > 15
        scheduleReconnect("buffering acima de 15 s")
    else if state = "playing"
        perfil = playingPerfil()
        behind = m.video.duration - m.video.position
        ' depois de um pulo, 10 s de carência: se a Roku teimar em ficar mais atrás, não vira um pula-pula
        if m.video.duration > 0 and m.video.position > 0 and behind > LateLimitSeconds(perfil) and m.clock.TotalSeconds() >= m.seekingUntil + 5
            print "[tvsweb] "; behind; " s atrás do ao vivo (limite "; LateLimitSeconds(perfil); " s, perfil "; perfil; "), pulando para a borda"
            m.seekingUntil = m.clock.TotalSeconds() + 5
            m.video.seek = m.video.duration - LiveEdgeOffsetSeconds(perfil)
        end if
    end if
end sub

' falha no vídeo: faixa discreta e nova tentativa em 3 s, 10 s, 30 s (e 30 s dali em diante)
sub scheduleReconnect(reason as String)
    if m.reconnectPending then return
    delays = [3, 10, 30]
    delay = delays[2]
    if m.reconnectAttempt < 3 then delay = delays[m.reconnectAttempt]
    m.reconnectAttempt = m.reconnectAttempt + 1
    print "[tvsweb] reconectando em "; delay; " s: "; reason
    m.reconnectPending = true
    m.watchTimer.control = "stop"
    m.video.control = "stop"
    m.reconnect.visible = true
    m.reconnectTimer.duration = delay
    m.reconnectTimer.control = "start"
end sub

sub onReconnectTimer()
    m.reconnectPending = false
    requestStream()
end sub

sub showMessage(title as String, subtitle as String)
    m.messageText.text = title
    m.messageSub.text = subtitle
    m.showingMessage = true
    m.message.visible = not m.statusOpen
end sub

sub hideMessage()
    m.showingMessage = false
    m.message.visible = false
end sub

' "/dvr/api/..." -> "http://host:porta/dvr/api/..." (host e porta da URL do servidor)
function absoluteUrl(path as String) as String
    if LCase(Left(path, 4)) = "http" then return path
    sep = Instr(1, m.serverUrl, "://")
    rest = Mid(m.serverUrl, sep + 3)
    slash = Instr(1, rest, "/")
    host = rest
    if slash > 0 then host = Left(rest, slash - 1)
    return Left(m.serverUrl, sep + 2) + host + path
end function

' ---------------------------------------------------------------- MediaWeb

sub startMediaweb()
    c = m.config
    if c.pronta = false
        ' o servidor ainda está convertendo para esta tela: segue com o que tem e pergunta de novo
        print "[tvsweb] mediaweb: servidor ainda convertendo a v"; c.playlist_version
        if m.mwItens = invalid then tryCachedMediaweb()
        if m.mwItens = invalid then showMessage("Preparando a MediaWeb...", "O servidor está preparando os arquivos para esta tela. Ela começa sozinha.")
        m.mwRetryTimer.control = "start"
        return
    end if
    if c.playlist_version = m.mwVersion and m.mwItens <> invalid
        showMediaweb()
        return
    end if
    if c.itens = invalid or c.itens.Count() = 0
        print "[tvsweb] mediaweb: playlist v"; c.playlist_version; " vazia"
        stopMediaweb()
        m.mwVersion = c.playlist_version
        regWrite("mw_playlist", FormatJson({ version: c.playlist_version, itens: [] }))
        showMessage("MediaWeb sem arquivos", "Envie imagens ou vídeos para esta TV na aba MediaWeb do painel.")
        sendHeartbeatNow()
        return
    end if
    prepararPlaylist(c.playlist_version, c.itens)
end sub

sub onMwRetryTimer()
    if m.config <> invalid and isMediaweb(m.config.modo) then loadConfig()
end sub

' baixa as imagens da playlist nova; ela só entra na tela quando o download acabar
sub prepararPlaylist(version as Integer, itens as Object)
    if m.mwBaixando and m.mwBaixandoVersion = version then return
    m.mwGen = m.mwGen + 1
    m.mwBaixando = true
    m.mwBaixandoVersion = version
    pedido = []
    for each it in itens
        it.url = absoluteUrl(it.url)
        ext = Mid(it.url, Instr(1, it.url, it.sha256 + ".") + Len(it.sha256) + 1)
        pedido.Push({ id: it.id, tipo: it.tipo, url: it.url, sha256: it.sha256, ext: ext })
    end for
    m.mwBaixandoItens = itens
    print "[tvsweb] mediaweb: baixando a v"; version; " ("; itens.Count(); " item(ns))"
    task = CreateObject("roSGNode", "DownloadTask")
    task.request = { gen: m.mwGen, itens: pedido }
    task.observeField("response", "onMwDownload")
    task.control = "RUN"
    m.mwTask = task
end sub

sub onMwDownload(event as Object)
    res = event.getData()
    if res.gen <> m.mwGen then return
    m.mwBaixando = false
    itens = m.mwBaixandoItens
    for each it in itens
        local = res.locais[it.sha256]
        if local <> invalid then it.local = local
    end for
    nova = { version: m.mwBaixandoVersion, itens: itens }
    regWrite("mw_playlist", FormatJson(nova))
    if m.mwItens = invalid or m.mwItens.Count() = 0
        aplicarPlaylist(nova)
    else
        print "[tvsweb] mediaweb: v"; nova.version; " pronta, entra na próxima troca de item"
        m.mwPendente = nova
    end if
end sub

sub aplicarPlaylist(p as Object)
    m.mwItens = p.itens
    m.mwVersion = p.version
    m.mwIdx = -1
    m.mwPendente = invalid
    print "[tvsweb] mediaweb: tocando a v"; p.version; " ("; p.itens.Count(); " item(ns))"
    hideMessage()
    showMediaweb()
    sendHeartbeatNow()   ' confirma a versão para o painel ficar "Atualizada"
    proximoItem()
end sub

' sem servidor: a última playlist guardada (imagens do cachefs:, vídeos pela URL)
sub tryCachedMediaweb()
    texto = regRead("mw_playlist")
    if texto = "" then return
    p = ParseJson(texto)
    if p = invalid or p.itens = invalid or p.itens.Count() = 0 then return
    print "[tvsweb] mediaweb: usando a playlist guardada (v"; p.version; ")"
    aplicarPlaylist(p)
end sub

sub showMediaweb()
    m.showingMediaweb = true
    m.mediaweb.visible = not m.statusOpen
end sub

sub stopMediaweb()
    m.mwGen = m.mwGen + 1   ' respostas de downloads em andamento são ignoradas
    m.mwBaixando = false
    m.mwTimer.control = "stop"
    m.mwRetryTimer.control = "stop"
    m.mwFade.control = "stop"
    m.mwVideo.control = "stop"
    m.mwVideo.visible = false
    for each k in ["A", "B"]
        m.mwPosters[k].opacity = 0
        m.mwPosters[k].uri = ""
    end for
    m.mwTopo = ""
    m.mwAguardando = ""
    m.mwItens = invalid
    m.mwPendente = invalid
    m.mwVersion = -1
    m.mwItemId = invalid
    m.showingMediaweb = false
    m.mediaweb.visible = false
end sub

sub proximoItem()
    if m.mwPendente <> invalid
        p = m.mwPendente
        m.mwPendente = invalid
        m.mwItens = p.itens
        m.mwVersion = p.version
        m.mwIdx = -1
        print "[tvsweb] mediaweb: trocou para a v"; p.version
        sendHeartbeatNow()
    end if
    if m.mwItens = invalid or m.mwItens.Count() = 0 then return
    m.mwIdx = (m.mwIdx + 1) mod m.mwItens.Count()
    item = m.mwItens[m.mwIdx]
    m.mwItemId = item.id
    if item.tipo = "video"
        tocarVideo(item)
    else
        mostrarImagem(item)
    end if
end sub

sub mostrarImagem(item as Object)
    uri = item.url
    if item.local <> invalid then uri = item.local
    proximo = "B"
    if m.mwTopo = "B" then proximo = "A"
    atual = m.mwTopo
    if atual <> "" and m.mwPosters[atual].uri = uri and not m.mwVideo.visible
        ' a mesma imagem de novo (playlist de um item só): só conta o tempo outra vez
        iniciarTimer(item.duracao_s)
        return
    end if
    poster = m.mwPosters[proximo]
    m.mwAguardando = proximo
    if poster.uri = uri and poster.loadStatus = "ready"
        trocarImagem()
    else
        poster.uri = uri
    end if
end sub

sub onMwPosterLoad(event as Object)
    node = event.getRoSGNode()
    if m.mwAguardando = "" or not node.isSameNode(m.mwPosters[m.mwAguardando]) then return
    status = event.getData()
    if status = "ready"
        trocarImagem()
    else if status = "failed"
        print "[tvsweb] mediaweb: imagem não carregou ("; node.uri; "), indo para a próxima"
        m.mwAguardando = ""
        iniciarTimer(1)
    end if
end sub

' fade: a imagem nova aparece enquanto a anterior some
sub trocarImagem()
    novo = m.mwAguardando
    m.mwAguardando = ""
    if m.mwVideo.visible
        m.mwVideo.control = "stop"
        m.mwVideo.visible = false
    end if
    m.mwFade.control = "stop"
    m.mwFadeIn.fieldToInterp = m.mwPosters[novo].id + ".opacity"
    if m.mwTopo <> ""
        m.mwFadeOut.fieldToInterp = m.mwPosters[m.mwTopo].id + ".opacity"
    else
        outro = "A"
        if novo = "A" then outro = "B"
        m.mwFadeOut.fieldToInterp = m.mwPosters[outro].id + ".opacity"
    end if
    m.mwFade.control = "start"
    m.mwTopo = novo
    iniciarTimer(m.mwItens[m.mwIdx].duracao_s)
end sub

sub tocarVideo(item as Object)
    content = CreateObject("roSGNode", "ContentNode")
    content.url = item.url
    content.streamFormat = "mp4"
    m.mwVideo.content = content
    m.mwVideo.control = "play"
    ' a imagem anterior fica na tela até o vídeo começar (sem tela preta); trava longa pula o vídeo
    duracao = 30
    if item.duracao_s <> invalid then duracao = Int(item.duracao_s)
    iniciarTimer(duracao + 30)
end sub

sub onMwVideoState()
    state = m.mwVideo.state
    if m.mwItens = invalid then return
    if state = "playing"
        m.mwVideo.visible = true
    else if state = "finished"
        proximoItem()
    else if state = "error"
        print "[tvsweb] mediaweb: vídeo "; m.mwItemId; " falhou ("; m.mwVideo.errorCode; " "; m.mwVideo.errorMsg; "), indo para o próximo"
        m.estadoExtra = "erro_video:" + m.mwItemId.ToStr()
        proximoItem()
    end if
end sub

sub iniciarTimer(segundos as Dynamic)
    m.mwTimer.control = "stop"
    s = 10
    if segundos <> invalid and segundos > 0 then s = segundos
    m.mwTimer.duration = s
    m.mwTimer.control = "start"
end sub

sub onMwTimer()
    if m.mwItens = invalid then return
    item = m.mwItens[m.mwIdx]
    if item <> invalid and item.tipo = "video" and m.mwVideo.state <> "finished"
        print "[tvsweb] mediaweb: vídeo "; item.id; " passou do tempo, indo para o próximo"
        m.mwVideo.control = "stop"
    end if
    proximoItem()
end sub

sub sendHeartbeatNow()
    m.busy.heartbeat = false
    sendHeartbeat()
end sub

function uiResolution() as String
    r = m.device.GetUIResolution()
    return r.width.ToStr() + "x" + r.height.ToStr()
end function

' ---------------------------------------------------------------- URL do servidor

sub showUrlDialog()
    dlg = CreateObject("roSGNode", "StandardKeyboardDialog")
    dlg.title = "Endereço do servidor"
    dlg.message = ["URL base do TV'sWEB, por exemplo http://192.168.10.5:8088/tv"]
    if m.serverUrl = ""
        dlg.text = DefaultServerUrl()
        dlg.buttons = ["Salvar"]
    else
        dlg.text = m.serverUrl
        dlg.buttons = ["Salvar", "Cancelar"]
    end if
    dlg.observeField("buttonSelected", "onUrlDialogButton")
    dlg.observeField("wasClosed", "onUrlDialogClosed")
    m.top.dialog = dlg
end sub

sub onUrlDialogButton()
    dlg = m.top.dialog
    if dlg.buttonSelected <> 0
        dlg.close = true
        return
    end if
    url = dlg.text.Trim()
    while Right(url, 1) = "/"
        url = Left(url, Len(url) - 1)
    end while
    if LCase(Left(url, 7)) <> "http://" and LCase(Left(url, 8)) <> "https://"
        dlg.message = ["A URL precisa começar com http:// ou https://"]
        return
    end if
    print "[tvsweb] novo servidor: "; url
    regWrite("server_url", url)
    m.serverUrl = url
    dlg.close = true
    start()
end sub

sub onUrlDialogClosed()
    ' sem URL salva não há o que fazer: o diálogo volta (Back no primeiro uso)
    if m.serverUrl = "" then showUrlDialog()
end sub

' ---------------------------------------------------------------- HTTP

sub apiRequest(tag as String, method as String, path as String, body as Dynamic, withToken as Boolean)
    req = { tag: tag, gen: m.gen, method: method, url: m.serverUrl + path, body: body, token: "" }
    if withToken then req.token = m.token
    task = CreateObject("roSGNode", "ApiTask")
    task.request = req
    task.observeField("response", "onApiResponse")
    task.control = "RUN"
    m.tasks.Push(task) ' mantém o task vivo até a resposta chegar
end sub

sub onApiResponse(event as Object)
    res = event.getData()
    done = event.getRoSGNode()
    kept = []
    for each t in m.tasks
        if not t.isSameNode(done) then kept.Push(t)
    end for
    m.tasks = kept

    if res.gen <> m.gen
        print "[tvsweb] resposta antiga ignorada: "; res.tag
        return
    end if
    if res.tag = "pairStart"
        onPairStart(res)
    else if res.tag = "pairStatus"
        onPairStatus(res)
    else if res.tag = "config"
        onConfig(res)
    else if res.tag = "heartbeat"
        onHeartbeat(res)
    else if res.tag = "stream"
        onStream(res)
    end if
end sub

' ---------------------------------------------------------------- utilitários

function regRead(key as String) as String
    if m.reg.Exists(key) then return m.reg.Read(key)
    return ""
end function

sub regWrite(key as String, value as String)
    m.reg.Write(key, value)
    m.reg.Flush()
end sub

sub regDelete(key as String)
    m.reg.Delete(key)
    m.reg.Flush()
end sub

function isNonEmptyString(value as Dynamic) as Boolean
    return GetInterface(value, "ifString") <> invalid and value <> ""
end function

' "A7K2QX" -> "A 7 K 2 Q X" (mais fácil de ler de longe)
function spaced(code as String) as String
    out = ""
    for i = 1 to Len(code)
        if i > 1 then out = out + " "
        out = out + Mid(code, i, 1)
    end for
    return out
end function

function localIp() as String
    ips = m.device.GetIPAddrs()
    for each iface in ips
        return ips[iface]
    end for
    return "sem rede"
end function

function nowText() as String
    dt = CreateObject("roDateTime")
    dt.ToLocalTime()
    return pad2(dt.GetHours()) + ":" + pad2(dt.GetMinutes()) + ":" + pad2(dt.GetSeconds())
end function

function pad2(n as Integer) as String
    s = n.ToStr()
    if Len(s) < 2 then s = "0" + s
    return s
end function
