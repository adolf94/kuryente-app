import { queryOptions, useMutation, useQuery, type UseQueryOptions } from "@tanstack/react-query"
import api from "../utils/api"
import { queryClient } from "../App"
import { Label } from "@mui/icons-material"
import moment from "moment"

export const PAYMENT = "payment"
export const getPayments = ()=>{
    return   api.get<any[]>("/payments")
    .then(e=>{
      return e.data
    })
}

interface UseQueryOptionsMod extends Partial<UseQueryOptions> {
    unsetPlaceholder?: boolean
}   


export const useAllPayments = (queryOptions?: UseQueryOptionsMod) =>  useQuery<any>({
    placeholderData:queryOptions?.unsetPlaceholder ? undefined :[],
    ...(queryOptions|| {}),
        queryKey: [PAYMENT],
        queryFn: ()=>getPayments(),
        networkMode:'online',
    })

export const usePaymentMutation = ()=>{
    const add_admin = useMutation({
        mutationFn:(data: any)=>{
            return api.post("/record_payment", data)
            .then((res)=>{
                return res.data
            })
        },
        onSuccess:(data)=>{
            queryClient.setQueryData<any[]>([PAYMENT], (prev)=>[...(prev||[]), data.payment])
        }
    })

    const decide_admin = useMutation({
        mutationFn:({id,decision,rate}:{id:string,decision:string,rate?:number})=>{
            return api.post("/decide_payment", {
                id: id,
                newStatus:decision,
                ...(rate != null ? { rate } : {})
              }).then((res)=>{
                return res.data
              })
        },
        onSuccess:(data)=>{
            queryClient.setQueryData([PAYMENT], (prev)=>[...prev, data.payment])
        }
    })

    // Re-runs the realtime GCash check for a pending payment the user just uploaded
    const retry_payment = useMutation({
        mutationFn:(id: string)=>{
            return api.post("/retry_payment", { id }).then((res)=>{
                return res.data
            })
        },
        onSuccess:(data)=>{
            queryClient.setQueryData<any[]>([PAYMENT], (prev)=>(prev||[]).map((p: any)=>p.id === data.data.id ? data.data : p))
        }
    })

    return {add_admin, decide_admin, retry_payment}
}






export const READING = "reading"

export const getAllReadings = ()=>{
    
    return api.get<any[]>("/readings")
      .then(e=>{
        let sortedData = e.data.sort((a,b)=> a.date > b.date ? -1 : 1)
        let data = e.data.reduce((p,c)=>{
            let prev = sortedData.find(e=>e.date < c.date && e.type == c.type)
            if(!!prev){
                c.dateStart = moment(prev.date).clone().add("day",1).format("YYYY-MM-DD"),
                c.dateEnd = c.date
            }
            p.push(c)
            return p
        },[])


        return e.data
      })
}
export const useAllReading = (queryOptions? : UseQueryOptionsMod)=>useQuery<any>({
    placeholderData:queryOptions?.unsetPlaceholder ? undefined :[],
    ...(queryOptions|| {}),
    queryKey: [READING],
    queryFn: ()=>getAllReadings(),
})

export const useReadingMutation = ()=>{

    const add_reading = useMutation({
        mutationFn: (data)=>{
            return api.post<any>("add_reading", data).then(e=>e.data)
        },
        onSuccess:(data)=>{
            queryClient.setQueryData([READING], (prev)=>[...(prev||[]), data])
        }
    })

    return {add_reading}
}

export const BILL = "bill"
export const getBills = ()=>{

    return api<any[]>("/bills")
        .then(e=>e.data)
}
export const useAllBills = (queryOptions? : UseQueryOptionsMod)=>useQuery<any>({
    placeholderData:queryOptions?.unsetPlaceholder ? undefined :[],
    ...(queryOptions|| {}),
    queryKey : [BILL],
    queryFn: ()=>getBills(),
    networkMode:'online',
    
})

export const MASTER_BILL = "master_bill"
export const getMasterBills = ()=>{
    return api.get<any[]>("/master_bills")
        .then(e=>e.data)
}
export const useAllMasterBills = (queryOptions? : UseQueryOptionsMod)=>useQuery<any>({
    placeholderData:queryOptions?.unsetPlaceholder ? undefined :[],
    ...(queryOptions|| {}),
    queryKey : [MASTER_BILL],
    queryFn: ()=>getMasterBills(),
    networkMode:'online',
})