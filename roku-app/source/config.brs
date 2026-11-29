' Configuração fixa do app TV'sWEB. A URL só é usada como sugestão no primeiro
' uso: a que vale é a salva no registry (seção "exemplo", chave "server_url",
' nome mantido do app antigo para a TV não perder o token), trocada na TV pelo
' botão * (options).

function DefaultServerUrl() as String
    return "http://192.168.10.5:8088/tv"
end function

' prefixo das rotas do app no servidor (TV'sWEB). O app antigo usava /api/v1/tv
' atrás de /dvr; a URL salva com /dvr é trocada sozinha por /tv (MigrateServerUrl)
function ApiBase() as String
    return "/api/v1/app"
end function

' "http://host:8088/dvr" (app antigo, módulo dentro do DVRweb) -> "http://host:8088/tv".
' Qualquer outra URL fica como está.
function MigrateServerUrl(url as String) as String
    if LCase(Right(url, 4)) = "/dvr" then return Left(url, Len(url) - 4) + "/tv"
    return url
end function

function PairPollSeconds() as Integer
    return 3
end function

function HeartbeatSeconds() as Integer
    return 60
end function

' vigia do player: buffering travado (> 15 s) e atraso em relação ao ao vivo (LateLimitSeconds)
function WatchSeconds() as Integer
    return 1
end function

' atrasado demais: passou disso atrás da borda ao vivo, pula para ela.
' "baixa" = segmentos de 0,5 s no servidor; "normal" = 1 s
function LateLimitSeconds(perfil as String) as Float
    if perfil = "baixa" then return 3
    return 6
end function

' para onde o pulo leva: o mesmo EXT-X-START que o servidor manda (3 x 0,5 s / 2 x 1 s)
function LiveEdgeOffsetSeconds(perfil as String) as Float
    if perfil = "baixa" then return 1.5
    return 2
end function

' fallback: mais de RebufferMax() travadas em RebufferWindowSeconds() no perfil
' "baixa" e o app passa a pedir o "normal" até a próxima troca de configuração
function RebufferMax() as Integer
    return 3
end function

function RebufferWindowSeconds() as Integer
    return 120
end function

' segurar OK por esse tempo liga/desliga o relógio de medição de latência
function OkHoldSeconds() as Float
    return 2
end function

function RetrySeconds() as Integer
    return 10
end function

function HttpTimeoutMs() as Integer
    return 10000
end function
